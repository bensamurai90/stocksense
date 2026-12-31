"""Settings and constants. Everything tunable lives here."""

from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"

# Chart periods the UI offers. Anything else is rejected with a 422.
ALLOWED_PERIODS: tuple[str, ...] = ("5d", "1mo", "3mo", "6mo", "1y", "2y", "5y", "max")

# Yahoo tickers: letters, digits and the punctuation Yahoo uses (RELIANCE.NS, ^NSEI, GC=F, BRK-B, M&M.NS).
TICKER_PATTERN = r"^[A-Za-z0-9.\-\^=&]{1,25}$"

# How long upstream responses are reused, in seconds. Yahoo rate-limits aggressive callers,
# so every page load should not trigger a fresh fetch.
CACHE_TTL_HISTORY = int(os.getenv("CACHE_TTL_HISTORY", "300"))
CACHE_TTL_NEWS = int(os.getenv("CACHE_TTL_NEWS", "600"))
CACHE_TTL_SEARCH = int(os.getenv("CACHE_TTL_SEARCH", "3600"))

UPSTREAM_TIMEOUT_SECONDS = 8

# Any of these topics, about India. Google News search treats bare words as "all must
# match", which only finds big crisis stories, so the topics are OR-ed together.
# Bare words like "war" pull in film and sports stories, hence the market-specific
# terms and the exclusions.
NEWS_QUERY = (
    'India (economy OR RBI OR rupee OR inflation OR Sensex OR Nifty OR "stock market" '
    'OR "oil prices" OR geopolitical OR sanctions OR tariffs) -"box office" -movie -film -cricket'
)
# Without a when: window, Google News returns the most relevant stories, which can be
# months old. The server also drops anything older than NEWS_MAX_AGE_HOURS, in case
# Google ignores the window.
NEWS_WINDOW = "when:2d"
NEWS_MAX_AGE_HOURS = int(os.getenv("NEWS_MAX_AGE_HOURS", "72"))
NEWS_MAX_ITEMS = 5

# Comma-separated list of extra origins allowed to call the API from a browser.
# Empty (the default) means same-origin only, so the server can't be used as an open proxy.
CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]

LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO")

# Set only on the old deployment (stocksense-uc0h.onrender.com) so every visit there is sent
# permanently to the new address. Must be an https:// origin with no path, e.g.
# https://samjhomarket.onrender.com. Empty (the default) means no redirect.
REDIRECT_TO = os.getenv("REDIRECT_TO", "").strip().rstrip("/")

# ---- AI explanations (OpenRouter) ---------------------------------------
# The key is read from the environment only. Never commit it: set it in your
# host's dashboard (Render: Environment) or a local, git-ignored .env file.
OPENROUTER_API_KEY = os.getenv("OPENROUTER_API_KEY", "").strip()
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Paid endpoint by default (about $0.10 / $0.40 per million input / output tokens).
# "nvidia/nemotron-3.5-super-vl:free" also works but is rate limited.
OPENROUTER_MODEL = os.getenv("OPENROUTER_MODEL", "nvidia/nemotron-3.5-super-vl").strip()
AI_MODEL_LABEL = os.getenv("AI_MODEL_LABEL", "Nemotron 3.5 Super VL")
SITE_URL = os.getenv("SITE_URL", "")  # sent to OpenRouter for attribution, optional
AI_TIMEOUT_SECONDS = 45
AI_MAX_TOKENS = int(os.getenv("AI_MAX_TOKENS", "700"))
# Q&A answers are longer (about 120-220 words); reasoning is off, so this is all answer.
AI_ASK_MAX_TOKENS = int(os.getenv("AI_ASK_MAX_TOKENS", "1000"))
CACHE_TTL_AI = int(os.getenv("CACHE_TTL_AI", "900"))  # identical prompts reuse the answer
# Spending guards: AI requests per visitor (IP) per 10 minutes, and upstream calls per hour overall.
AI_RATE_PER_IP = int(os.getenv("AI_RATE_PER_IP", "30"))
AI_GLOBAL_PER_HOUR = int(os.getenv("AI_GLOBAL_PER_HOUR", "300"))
QUESTION_MAX_CHARS = 500
