"""Headline fetching from the Google News RSS search feed."""

from __future__ import annotations

import calendar
import logging
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any

import feedparser

from . import config
from .cache import ttl_cache

log = logging.getLogger(__name__)

_PARAMS = {"q": config.NEWS_QUERY, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
FEED_URL = "https://news.google.com/rss/search?" + urllib.parse.urlencode(_PARAMS)
BROWSE_URL = "https://news.google.com/search?" + urllib.parse.urlencode(_PARAMS)


def _is_web_link(url: str) -> bool:
    return urllib.parse.urlparse(url).scheme in ("http", "https")


def parse_entries(feed: Any, limit: int) -> list[dict[str, Any]]:
    items = []
    for entry in feed.entries:
        link = entry.get("link", "")
        title = entry.get("title", "").strip()
        if not title or not _is_web_link(link):  # never pass javascript: or data: links on
            continue
        published = None
        if entry.get("published_parsed"):
            ts = calendar.timegm(entry.published_parsed)
            published = datetime.fromtimestamp(ts, tz=timezone.utc).isoformat()
        source = entry.get("source") or {}
        items.append(
            {
                "title": title,
                "source": source.get("title") or "Unknown source",
                "link": link,
                "published": published,
            }
        )
        if len(items) >= limit:
            break
    return items


@ttl_cache(config.CACHE_TTL_NEWS)
def fetch_headlines(limit: int = config.NEWS_MAX_ITEMS) -> list[dict[str, Any]]:
    # Download ourselves so we control the timeout; feedparser's own fetch has none.
    req = urllib.request.Request(FEED_URL, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=config.UPSTREAM_TIMEOUT_SECONDS) as resp:
        raw = resp.read()
    feed = feedparser.parse(raw)
    if feed.bozo and not feed.entries:
        raise RuntimeError(f"Could not parse news feed: {feed.bozo_exception}")
    return parse_entries(feed, limit)
