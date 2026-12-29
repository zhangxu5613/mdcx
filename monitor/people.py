"""Write optional actor metadata beside the staged video, without touching the source."""

from pathlib import Path
import re
from xml.etree import ElementTree as ET
from urllib.parse import urlsplit
import ipaddress
import socket
import httpx
from mdcx import catalog


def save_photo(url, path, site, cfg):
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.port not in (None, 443):
        return False
    if any(not ipaddress.ip_address(addr[4][0]).is_global for addr in socket.getaddrinfo(u.hostname, 443)):
        return False
    with httpx.stream("GET", url, **catalog.client_kwargs(cfg, site)) as r:
        r.raise_for_status()
        content = bytearray()
        for chunk in r.iter_bytes():
            content.extend(chunk)
            if len(content) > 8000000:
                return False
    from io import BytesIO
    from PIL import Image

    with Image.open(BytesIO(content)) as im:
        if im.width * im.height > 20000000:
            return False
        with path.open("xb") as f:
            im.convert("RGB").save(f, "JPEG", quality=90)
    return True


def enrich(work, cfg, options):
    nfo = next(work.glob("*.nfo"), None)
    if not nfo or nfo.is_symlink():
        return
    tree = ET.parse(nfo)
    folder = work / ".actors"
    if folder.is_symlink():
        return
    order = options["actor_info_order"]
    images = options["actor_image_order"]
    ignore = set(options["disabled_actors"])
    if not options.get("tmdb_key"):
        ignore.add("tmdb")
    if not cfg.get("theporndb_api_token"):
        ignore.add("actor_tpdb")
    clients = {}
    for node in tree.findall("actor")[: options["actor_limit"]]:
        name = (node.findtext("name") or "").strip()
        safe = re.sub(r'[\\/\x00-\x1f:*?"<>|]', "_", name).strip(". ")[:65]
        if not safe:
            continue
        results = {}
        for site in dict.fromkeys(order + images):
            if site in ignore:
                continue
            try:
                if (
                    site in images
                    and site not in order
                    and any(results.get(s, {}).get("photo") for s in images[: images.index(site)])
                ):
                    continue
                if site not in clients:
                    clients[site] = catalog.Network(site, cfg)
                results[site] = catalog.lookup(site, name, cfg, clients[site])
            except Exception:
                continue
        if not any(results.values()):
            continue
        folder.mkdir(exist_ok=True)
        person = ET.Element("person")
        ET.SubElement(person, "name").text = name
        for src in order:
            item = results.get(src, {})
            if item.get("id"):
                ET.SubElement(person, "uniqueid", type=src).text = str(item["id"])
            for key in ("bio", "birthday"):
                if item.get(key) and person.find(key) is None:
                    ET.SubElement(person, key).text = catalog.clean(item[key])
        photo = folder / (safe + ".jpg")
        for src in images:
            url = results.get(src, {}).get("photo")
            if not url:
                continue
            try:
                if save_photo(url, photo, src, cfg):
                    thumb = node.find("thumb")
                    if thumb is None:
                        thumb = ET.SubElement(node, "thumb")
                    thumb.text = ".actors/" + photo.name
                    ET.SubElement(person, "thumb").text = photo.name
                    break
            except Exception:
                continue
        if len(person) > 1:
            target = folder / (safe + ".nfo")
            if not target.exists() and not target.is_symlink():
                ET.ElementTree(person).write(target, encoding="utf-8", xml_declaration=True)
    if folder.is_dir():
        temp = work / ".actor-metadata.tmp"
        with temp.open("xb") as stream:
            tree.write(stream, encoding="utf-8", xml_declaration=True)
        temp.replace(nfo)
