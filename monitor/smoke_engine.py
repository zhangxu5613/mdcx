"""Offline smoke test in the deployment image. Substitute only the site response."""

import json
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from worker import run

with TemporaryDirectory() as d:
    tmp = Path(d)
    data = json.loads(Path("/profile/config.json").read_text())
    data.update(download_files=["nfo"])
    profile = tmp / "test.json"
    profile.write_text(json.dumps(data))
    video = tmp / "TEST-123.mp4"
    video.write_bytes(b"video")
    mode = sys.argv[1]
    import mdcx.consts

    mdcx.consts.MARK_FILE = tmp / "MDCx.config"
    mdcx.consts.MARK_FILE.write_text(str(tmp / "config.json"))
    (tmp / "config.json").write_text(profile.read_text())
    from mdcx.core.file_crawler import FileScraper
    from mdcx.models.types import CrawlersResult

    async def fake(self, *args):
        if mode == "fail":
            return None
        r = CrawlersResult.empty()
        r.number = "TEST-123"
        r.title = "Offline test"
        r.mosaic = "有码"
        return r

    FileScraper.run = fake
    result = run(
        video,
        profile,
        tmp,
        {
            "scrape_mode": sys.argv[2] if len(sys.argv) > 2 else "normal",
            "field_configs.title.site_prority": ["javbus", "javdb"],
            "site_configs.javdb.custom_url": "https://example.org",
            "website_youma": ["javbus", "javdb"],
        },
    )
    from mdcx.core.scraper import manager
    from mdcx.config.enums import Website

    assert manager.config.website_youma == [Website.JAVBUS, Website.JAVDB]
    assert manager.config.get_site_url(Website.JAVDB) == "https://example.org"
    assert [x.value for k, v in manager.config.field_configs.items() if k.value == "title" for x in v.site_prority] == [
        "javbus",
        "javdb",
    ]
    print(mode, result, [p.name for p in tmp.glob("*.nfo")])
    assert result == (0 if mode == "success" else 2)
    assert (tmp / "TEST-123.nfo").exists() == (mode == "success")
