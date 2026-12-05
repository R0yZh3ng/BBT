"""Headlines from Google News' public RSS feeds."""
from __future__ import annotations

import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

BASE = "https://news.google.com/rss"
LOCALE = {"hl": "en-US", "gl": "US", "ceid": "US:en"}
TOPICS = {"top": None, "business": "BUSINESS", "tech": "TECHNOLOGY", "world": "WORLD",
          "science": "SCIENCE", "sports": "SPORTS"}
TTL = 300
_cache: dict[str, tuple[float, list[dict]]] = {}
_lock = threading.Lock()


def stock_query(watch: list[str]) -> str:
    """Search terms for the watchlist. Numeric exchange codes (HK, China) don't search usefully."""
    names = [s.removeprefix("US.").removesuffix("-USD") for s in watch
             if not s.startswith(("HK.", "SH.", "SZ."))]
    return "(" + " OR ".join(names[:10]) + ") stock when:2d" if names else "stock market when:1d"


def feed_url(topic: str, watch: list[str]) -> str:
    if topic == "stocks":
        return f"{BASE}/search?" + urllib.parse.urlencode({"q": stock_query(watch), **LOCALE})
    section = TOPICS[topic]  # KeyError for an unknown topic
    path = f"/headlines/section/topic/{section}" if section else ""
    return f"{BASE}{path}?" + urllib.parse.urlencode(LOCALE)


def parse(xml: bytes) -> list[dict]:
    out = []
    for item in ET.fromstring(xml).iter("item"):
        title, link = item.findtext("title") or "", item.findtext("link") or ""
        source = item.findtext("source") or ""
        if not title or not link.startswith("https://"):
            continue
        try:
            at = parsedate_to_datetime(item.findtext("pubDate") or "").timestamp()
        except (TypeError, ValueError):
            at = None
        out.append({"title": title.removesuffix(f" - {source}"), "source": source, "link": link, "time": at})
    return out[:40]


def headlines(topic: str, watch: list[str]) -> list[dict]:
    url = feed_url(topic, watch)
    with _lock:
        hit = _cache.get(url)
    if hit and hit[0] > time.monotonic():
        return hit[1]
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Dock"})
        with urllib.request.urlopen(req, timeout=8) as r:
            items = parse(r.read(2_000_000))
    except (OSError, ET.ParseError):
        if hit:
            return hit[1]  # stale beats empty
        raise
    if topic == "stocks":  # search results come ranked by relevance; show newest first
        items.sort(key=lambda i: -(i["time"] or 0))
    with _lock:
        if len(_cache) > 50:
            _cache.clear()
        _cache[url] = (time.monotonic() + TTL, items)
    return items
