import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree as ET
import httpx
from mdcx import catalog as c
from monitor import options, people, providers


class Source:
    base = "https://example.org"

    def __init__(self, key, *data):
        self.site = key
        self.responses = iter(data)
        self.cfg = {"tmdb_key": "fixture", "stashdb_key": "fixture", "theporndb_api_token": "fixture"}
        self.calls = []

    def __call__(self, path, **kwargs):
        self.calls.append((path, kwargs))
        obj = next(self.responses)
        return httpx.Response(
            200,
            content=obj if isinstance(obj, str) else json.dumps(obj),
            request=httpx.Request("GET", c.urljoin(self.base, path)),
        )


class CatalogTests(unittest.TestCase):
    def test_counts(self):
        self.assertEqual(len(providers.SITES), 42)
        self.assertEqual(len(providers.ACTOR_NAMES), 5)
        self.assertEqual(set(c.ACTORS), set(providers.ACTOR_NAMES))
        self.assertTrue(set(c.MOVIES) <= set(providers.SITES))

    def test_html(self):
        page = '<html><head><meta property="og:image" content="/cover.jpg"></head><body><h1>TEST-123 Movie</h1><a href="/actress/name">Jane</a></body></html>'
        for key in ("avbase", "miss_av", "avmoo", "xiao_huang_shu"):
            args = ['<a href="/movie/abc">TEST-123</a>'] if key in ("avmoo", "xiao_huang_shu") else []
            data = c.movie(Source(key, *args, page), "TEST-123")
            self.assertEqual(data["actors"], ["Jane"])
            self.assertEqual(data["thumb"], "https://example.org/cover.jpg")
        self.assertFalse(c.movie(Source("avbase", page), "TEST-12"))

    def test_avsox(self):
        src = Source(
            "avsox",
            {"data": [{"movieId": "a", "movieFanHao": "010125_001"}, {"movieId": "b", "movieFanHao": "010125-001"}]},
            {"data": {"movieFanHao": "010125-001", "title": "sample", "star": [{"starName": "Jane"}]}},
        )
        self.assertEqual(c.movie(src, "010125-001")["actors"], ["Jane"])
        self.assertEqual(src.calls[1][1]["json"][0], "b")

    def test_hbox(self):
        src = Source(
            "hbox_jp",
            {
                "content": {
                    "content_id": 111,
                    "title": "sample",
                    "category_code": "test",
                    "subcategory_code": "movie",
                    "img_src": "/p.jpg",
                }
            },
        )
        self.assertEqual(c.movie(src, "HBOX-111")["thumb"], "https://example.org/p.jpg")
        self.assertEqual(src.calls[0][0], "/home_api/content/111")

    def test_carib(self):
        src = Source(
            "carib",
            '<div class="movie-info section"><h1 itemprop="name">sample</h1><a itemprop="actor">A</a></div><a itemprop="actor">Other</a>',
        )
        data = c.movie(src, "010125-001")
        self.assertEqual(data["actors"], ["A"])
        self.assertEqual(data["release"], "2025-01-01")

    def test_stash(self):
        obj = {"code": "TEST-001", "id": "id", "title": "sample", "performers": [{"performer": {"name": "Jane"}}]}
        src = Source("stashdb", {"data": {"searchScenes": {"scenes": [obj]}}})
        self.assertEqual(c.movie(src, "TEST-001")["actors"], ["Jane"])
        self.assertEqual(src.calls[0][1]["headers"], {"ApiKey": "fixture"})
        src = Source("stashdb", {"data": {"searchScenes": {"scenes": [obj]}}})
        self.assertFalse(c.movie(src, "TEST-002"))

    def test_stash_fingerprint(self):
        src = Source(
            "stashdb",
            {"data": {"findScenesBySceneFingerprints": [[{"title": "movie", "id": "123", "performers": []}]]}},
        )
        src.cfg["oshash"] = "0123456789abcdef"
        self.assertEqual(c.movie(src, "TEST-123")["title"], "movie")
        self.assertEqual(src.calls[0][1]["json"]["variables"]["f"][0][0]["algorithm"], "OSHASH")

    def test_xchina_direct(self):
        src = Source("xiao_huang_shu", "<h1>Movie</h1>")
        self.assertEqual(c.movie(src, "XHS-abc123")["title"], "Movie")
        self.assertEqual(src.calls[0][0], "/video/id-abc123.html")

    def test_tmdb(self):
        src = Source(
            "tmdb",
            {"results": [{"id": 4, "name": "Jane"}]},
            {"id": 4, "name": "Jane", "profile_path": "/j.jpg", "biography": "test"},
        )
        self.assertEqual(c.actor(src, "Jane")["photo"], "https://image.tmdb.org/t/p/w500/j.jpg")
        self.assertEqual(src.calls[1][0], "/3/person/4")

    def test_tpdb(self):
        src = Source("actor_tpdb", {"data": [{"id": "4", "name": "Jane", "extras": {"birthday": "2000-01-01"}}]})
        self.assertEqual(c.actor(src, "Jane")["birthday"], "2000-01-01")
        self.assertEqual(src.calls[0][1]["headers"]["Authorization"], "Bearer fixture")

    def test_wiki(self):
        x = {
            "claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": "Q5"}}}}]},
            "descriptions": {"en": {"value": "actor"}},
            "labels": {},
        }
        src = Source("wikidata", {"search": [{"id": "Q123", "label": "Jane"}]}, {"entities": {"Q123": x}})
        self.assertEqual(c.actor(src, "Jane")["bio"], "actor")

    def test_write_actor(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(c, "lookup", return_value={"id": "Q123", "bio": "actor"}),
        ):
            root = Path(tmp)
            (root / "video.nfo").write_text("<movie><actor><name>Jane</name></actor></movie>")
            people.enrich(root, {}, dict(options.CUSTOM, actor_image_order=[]))
            self.assertEqual(ET.parse(root / ".actors/Jane.nfo").findtext("bio"), "actor")

    def test_secrets(self):
        self.assertTrue({"tmdb_key", "stashdb_key"} <= options.SECRETS)
        for key in ["tmdb", "actor_tpdb", "stashdb"]:
            self.assertEqual(
                providers.probe(key, {"use_proxy": True, "proxy": "http://localhost:1"})["label"], "未配置密钥"
            )

    def test_rules(self):
        with patch.object(
            options,
            "public",
            return_value={**options.CUSTOM, "write_nfo": True, "use_proxy": False, "scrape_like": "info"},
        ):
            old = {"rules": {"avbase": {"cookie": "fixture"}}}
            result = options.validate({"rules": {"avbase": {"parallel": 2, "blocked": ["poster"]}}}, old, {})
            self.assertEqual(result["rules"]["avbase"]["cookie"], "fixture")
            for patch_value in ({"parallel": 0}, {"ua": "bad\nheader"}, {"blocked": ["bad"]}):
                with self.assertRaises(ValueError):
                    options.validate({"rules": {"avbase": patch_value}}, old, {})

    def test_preserve_priority(self):
        base = {"website_wuma": ["javdb"], "field_configs": {"title": {"site_prority": ["dmm"]}}}
        merged = options.merge(base, {})
        self.assertEqual(merged["website_wuma"][:2], ["javdb", "carib"])
        self.assertEqual(merged["field_configs"]["title"]["site_prority"][0], "dmm")
        self.assertEqual(options.merge(base, {"website_wuma": ["javdb"]})["website_wuma"], ["javdb"])
