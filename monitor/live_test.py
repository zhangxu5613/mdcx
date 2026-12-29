"""Opt-in smoke test with a synthetic file in a temporary directory, no library changes."""

import json, sys
from pathlib import Path
from tempfile import TemporaryDirectory
from worker import run

with TemporaryDirectory() as d:
    tmp = Path(d)
    cfg = json.loads(Path("/profile/config.json").read_text())
    cfg.update(
        download_files=["nfo"],
        download_hd_pics=[],
        emby_on=[],
        actor_photo_kodi_auto=False,
        title_sehua=False,
        title_sehua_zh=False,
        scrape_like="single",
        website_single=sys.argv[1] if len(sys.argv) > 1 else "carib",
        retry=1,
        timeout=8,
    )
    for f in cfg["field_configs"].values():
        f["translate"] = False
    profile = tmp / "test.json"
    profile.write_text(json.dumps(cfg))
    video = tmp / ((sys.argv[2] if len(sys.argv) > 2 else "010125-001") + ".mp4")
    video.write_bytes(b"test")
    result = run(video, profile, tmp, {})
    from mdcx import catalog

    print("provider", catalog.STATS, "exit", result)
    from xml.etree import ElementTree as ET

    assert catalog.STATS and catalog.STATS[0]["site"] == cfg["website_single"]
    assert result == 0
    nfo = ET.parse(video.with_suffix(".nfo")).getroot()
    print(
        "title length",
        len(nfo.findtext("title") or ""),
        "actor count",
        len(nfo.findall("actor")),
        "date",
        nfo.findtext("premiered"),
    )
    assert nfo.findtext("title")
