"""One isolated MDCx job. Exit 0 = success, 2 = scrape failure."""

import json
import os
import sys
import tempfile
from pathlib import Path


def run(video, profile, scratch, overrides=None, trace=None):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt5.QtWidgets import QApplication

    _app = QApplication([])
    from mdcx import consts

    consts.MARK_FILE = scratch / "MDCx.config"
    consts.MARK_FILE.write_text(str(scratch / "config.json"))
    from options import merge, CUSTOM, pv
    from mdcx import catalog
    from urllib.parse import urlsplit
    import time

    opts = {**CUSTOM, **(overrides or {})}
    catalog.POLICIES = opts["rules"]
    catalog.KEYS = {"stash_hash": opts["stash_hash"], "stashdb_key": opts["stashdb_key"], "tmdb_key": opts["tmdb_key"]}

    cfg = merge(json.loads(profile.read_text()), overrides or {})
    cfg.update(
        media_path=str(video.parent),
        main_mode={"normal": 1, "video": 2, "update": 3, "read": 1}[opts["scrape_mode"]],
        update_mode="c",
        thread_number=1,
        success_file_move=False,
        failed_file_move=False,
        success_file_rename=False,
        del_empty_folder=False,
        soft_link=0,
        auto_link=False,
        scrape_softlink_path=False,
        success_output_folder="success",
        failed_output_folder="failed",
        softlink_path="links",
        no_escape=[],
        file_size=0,
    )
    if opts["organize_mode"] == "inplace":
        cfg["pic_simple_name"] = False
    if "tpdb_hash" in (overrides or {}):
        cfg["switch_on"] = [x for x in cfg["switch_on"] if x != "theporndb_no_hash"]
        if not opts["tpdb_hash"]:
            cfg["switch_on"].append("theporndb_no_hash")
    cfg["switch_on"] = [
        s
        for s in cfg["switch_on"]
        if s not in ("timed_scrape", "auto_start", "auto_exit", "rest_scrape", "remain_task")
    ]
    if (overrides or {}).get("write_nfo", True) and "nfo" not in cfg["download_files"]:
        cfg["download_files"].append("nfo")
    (scratch / "config.json").write_text(json.dumps(cfg))
    from mdcx.core.scraper import (
        CrawlerProvider,
        FileMode,
        Flags,
        Scraper,
        executor,
        manager,
    )

    if manager.load():
        raise RuntimeError("invalid MDCx settings")
    trace_file = None
    if trace:
        trace_file = Path(trace).open("a", encoding="utf-8")
        from mdcx.signals import signal_qt

        def capture(text):
            trace_file.write(str(text) + "\n")
            trace_file.flush()

        signal_qt.log_text.connect(capture)
    disabled = set((overrides or {}).get("disabled_sites", []))

    class Tracked:
        def __init__(self, crawler, key):
            self.crawler = crawler
            self.key = key

        async def run(self, task):
            start = time.monotonic()
            token = catalog.CURRENT.set((self.key, urlsplit(pv.address(self.key, cfg)).hostname))
            try:
                response = await self.crawler.run(task)
                obj = response.data
                if obj:
                    for name in catalog.policy(self.key).get("blocked", []):
                        setattr(obj, name, [] if isinstance(getattr(obj, name), list) else "")
                catalog.outcome(self.key, start, obj and obj.title, "命中" if obj and obj.title else "未命中")
                return response
            except BaseException as exc:
                catalog.outcome(self.key, start, False, type(exc).__name__)
                raise
            finally:
                catalog.CURRENT.reset(token)

    class SelectedProviders(CrawlerProvider):
        category_first = opts["category_first"]

        def category(self, number):
            for field, value in [("category_words", number), ("path_words", opts.get("_input", str(video)))]:
                for rule in opts[field]:
                    label, word = rule.split("=", 1)
                    if word.casefold() in value.casefold():
                        return next(k for k, v in pv.CATEGORIES.items() if v == label)
            return None

        async def get(self, site):
            if site.value in disabled:
                raise ValueError("数据源已禁用")
            if site.value == "stashdb" and not opts.get("stashdb_key"):
                raise ValueError("未配置 StashDB API Key")
            return Tracked(await super().get(site), site.value)

    engine = Scraper(SelectedProviders(manager.config, manager.computed.async_client))
    try:
        executor.run(engine.run(FileMode.Default, [video]))
        if Flags.succ_count == 1 and not Flags.fail_count and opts["scrape_mode"] == "video":
            # Only the staging area uses this NFO, for the monitor naming templates.
            import xml.etree.ElementTree as ET

            root = ET.Element("movie")
            record = next(iter(Flags.json_data_dic.values()), None)
            if record:
                for tag, field in (
                    ("num", "number"),
                    ("title", "title"),
                    ("year", "year"),
                    ("studio", "studio"),
                    ("director", "director"),
                    ("set", "series"),
                ):
                    ET.SubElement(root, tag).text = str(getattr(record.data, field, "") or "")
                actor = getattr(record.data, "actor", "")
                ET.SubElement(ET.SubElement(root, "actor"), "name").text = str(
                    actor[0] if isinstance(actor, list) and actor else actor or ""
                )
            ET.ElementTree(root).write(video.with_suffix(".nfo"), encoding="utf-8")
        elif Flags.succ_count == 1 and not Flags.fail_count and opts["enrich_actors"]:
            from people import enrich

            try:
                enrich(video.parent, {**cfg, **catalog.KEYS}, opts)
            except Exception as exc:
                catalog.outcome("actors", time.monotonic(), False, type(exc).__name__)
    finally:
        if len(sys.argv) >= 4 and Path(sys.argv[0]).name == "worker.py":
            Path(sys.argv[3]).write_text(json.dumps(catalog.STATS))
        if trace_file:
            trace_file.write("站点查询明细: " + json.dumps(catalog.STATS, ensure_ascii=False) + "\n")
            trace_file.close()
    if Flags.succ_count == 1 and not Flags.fail_count:
        return 0
    return 2 if Flags.fail_count else 3


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as tmp:
        sys.exit(
            run(
                Path(sys.argv[1]),
                Path(sys.argv[2]),
                Path(tmp),
                json.loads(sys.stdin.read() or "{}"),
                Path(sys.argv[4]) if len(sys.argv) > 4 else None,
            )
        )
