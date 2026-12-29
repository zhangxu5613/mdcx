"""One isolated MDCx job. Exit 0 = success, 2 = scrape failure."""

import json
import os
import sys
import tempfile
from pathlib import Path


def run(video, profile, scratch, overrides=None):
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    from PyQt5.QtWidgets import QApplication

    _app = QApplication([])
    from mdcx import consts

    consts.MARK_FILE = scratch / "MDCx.config"
    consts.MARK_FILE.write_text(str(scratch / "config.json"))
    from options import merge

    cfg = merge(json.loads(profile.read_text()), overrides or {})
    cfg.update(
        media_path=str(video.parent),
        main_mode=1,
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
    disabled = set((overrides or {}).get("disabled_sites", []))

    class SelectedProviders(CrawlerProvider):
        async def get(self, site):
            if site.value in disabled:
                raise ValueError("数据源已禁用")
            return await super().get(site)

    engine = Scraper(SelectedProviders(manager.config, manager.computed.async_client))
    executor.run(engine.run(FileMode.Default, [video]))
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
            )
        )
