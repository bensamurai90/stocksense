"""Headline fetching from the Google News RSS search feed.

Google News search feeds are ordered by relevance, not date, and without a
`when:` window they happily return stories that are months old. So we:
  1. ask for a recent window (config.NEWS_WINDOW),
  2. drop anything older than config.NEWS_MAX_AGE_HOURS ourselves, and
  3. sort newest first before taking the top few, and
  4. skip near-duplicates (one wire story syndicated by several outlets).
"""

from __future__ import annotations

import calendar
import logging
import re
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from typing import Any

import feedparser

from . import config
from .cache import ttl_cache

log = logging.getLogger(__name__)


def feed_url(query: str, window: str, browse: bool = False) -> str:
    params = {"q": f"{query} {window}", "hl": "en-IN", "gl": "IN", "ceid": "IN:en"}
    base = "https://news.google.com/search?" if browse else "https://news.google.com/rss/search?"
    return base + urllib.parse.urlencode(params)


FEED_URL = feed_url(config.NEWS_QUERY, config.NEWS_WINDOW)
BROWSE_URL = feed_url(config.NEWS_QUERY, config.NEWS_WINDOW, browse=True)
COMPANY_NEWS_WINDOW = "when:7d"
COMPANY_NEWS_MAX_AGE_HOURS = 24 * 8


def _is_web_link(url: str) -> bool:
    return urllib.parse.urlparse(url).scheme in ("http", "https")


def _clean_title(title: str, source: str) -> str:
    """Google appends ' - Source Name' to every title; we show the source separately."""
    if not source:
        return title
    for sep in (" - ", " | "):
        while title.endswith(f"{sep}{source}"):
            title = title[: -len(sep + source)].rstrip()
    return title


_WORD = re.compile(r"[a-z0-9]{3,}")
# Words that appear in most headlines this query returns, so sharing them says nothing.
_COMMON = {
    "india",
    "indian",
    "india's",
    "indias",
    "about",
    "after",
    "amid",
    "their",
    "there",
    "which",
    "would",
    "could",
    "says",
}


def _words(title: str) -> set[str]:
    return set(_WORD.findall(title.lower()))


def _distinctive(words: set[str]) -> set[str]:
    # Crude singular form, so "tariffs" and "tariff" match.
    return {w[:-1] if w.endswith("s") else w for w in words if len(w) >= 5 and w not in _COMMON}


def is_near_duplicate(title: str, seen: list[set[str]]) -> bool:
    """True if this looks like the same story as a headline already kept.

    Outlets reword syndicated stories ("Canada, India agree to slash tariffs" /
    "Canada, India clinch trade deal to cut tariffs"), so besides overall word
    overlap we also treat two shared distinctive words (5+ letters) as the same story.
    """
    words = _words(title)
    if not words:
        return False
    for other in seen:
        if len(words & other) / len(words | other) >= 0.5:
            return True
        if len(_distinctive(words) & _distinctive(other)) >= 2:
            return True
    return False


def parse_entries(
    feed: Any,
    limit: int,
    max_age_hours: int = config.NEWS_MAX_AGE_HOURS,
    now: datetime | None = None,
) -> list[dict[str, Any]]:
    """Newest-first headlines published within max_age_hours.

    Entries without a publish date are dropped: we can't show them as current news.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - timedelta(hours=max_age_hours)
    items = []
    for entry in feed.entries:
        link = entry.get("link", "")
        raw_title = entry.get("title", "").strip()
        if not raw_title or not _is_web_link(link):  # never pass javascript: or data: links on
            continue
        if not entry.get("published_parsed"):
            continue
        published = datetime.fromtimestamp(calendar.timegm(entry.published_parsed), tz=timezone.utc)
        if published < cutoff:
            continue
        source = (entry.get("source") or {}).get("title") or "Unknown source"
        items.append(
            {
                "title": _clean_title(raw_title, source),
                "source": source,
                "link": link,
                "published": published.isoformat(),
            }
        )
    items.sort(key=lambda i: i["published"], reverse=True)
    kept: list[dict[str, Any]] = []
    seen: list[set[str]] = []
    for item in items:
        if is_near_duplicate(item["title"], seen):
            continue
        kept.append(item)
        seen.append(_words(item["title"]))
        if len(kept) >= limit:
            break
    return kept


def _download_feed(url: str) -> Any:
    # Download ourselves so we control the timeout; feedparser's own fetch has none.
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=config.UPSTREAM_TIMEOUT_SECONDS) as resp:
        raw = resp.read()
    feed = feedparser.parse(raw)
    if feed.bozo and not feed.entries:
        raise RuntimeError(f"Could not parse news feed: {feed.bozo_exception}")
    return feed


@ttl_cache(config.CACHE_TTL_NEWS)
def fetch_headlines(limit: int = config.NEWS_MAX_ITEMS) -> list[dict[str, Any]]:
    """Market-wide headlines from the past couple of days."""
    feed = _download_feed(FEED_URL)
    items = parse_entries(feed, limit)
    log.info("News feed: %d entries, %d within %dh", len(feed.entries), len(items), config.NEWS_MAX_AGE_HOURS)
    return items


@ttl_cache(config.CACHE_TTL_NEWS)
def fetch_company_headlines(query: str, limit: int = 5) -> list[dict[str, Any]]:
    """One company's headlines from the past week, newest first, duplicates removed."""
    feed = _download_feed(feed_url(query, COMPANY_NEWS_WINDOW))
    return parse_entries(feed, limit, max_age_hours=COMPANY_NEWS_MAX_AGE_HOURS)
