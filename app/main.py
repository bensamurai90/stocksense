"""FastAPI app: JSON API under /api, static frontend at /."""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Path, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from . import config, market, news, prompts

logging.basicConfig(level=config.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stocksense")

app = FastAPI(title="StockSense India API", version="2.0.0")

if config.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_methods=["GET"],
        allow_headers=["*"],
    )

UPSTREAM_ERROR = "Market data provider is unavailable right now. Please try again shortly."

Period = Annotated[str, Query(pattern="^(" + "|".join(config.ALLOWED_PERIODS) + ")$")]
Ticker = Annotated[str, Path(pattern=config.TICKER_PATTERN)]


@app.get("/api/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/search")
async def search_tickers(q: Annotated[str, Query(max_length=50)] = "") -> list[dict[str, str]]:
    q = q.strip()
    if not q:
        return []
    try:
        return await asyncio.to_thread(market.search_symbols, q)
    except Exception:
        log.warning("Ticker search failed for %r", q, exc_info=True)
        return []  # autocomplete is optional; fail quietly


@app.get("/api/stock/{ticker}")
async def get_stock(ticker: Ticker, period: Period = "1mo") -> dict[str, Any]:
    """Price history, 52-week range and an AI prompt for one stock.

    Works for Indian (.NS / .BO) and global tickers. A bare symbol like RELIANCE
    is tried as-is first and then on NSE.
    """
    try:
        snap = await asyncio.to_thread(market.get_stock_snapshot, ticker, period)
    except Exception:
        log.exception("Stock fetch failed for %s (%s)", ticker, period)
        raise HTTPException(status_code=502, detail=UPSTREAM_ERROR) from None
    if snap is None:
        raise HTTPException(status_code=404, detail=f"No price data found for '{ticker.upper()}'.")
    data = snap.to_dict()
    data["ai_prompt"] = prompts.stock_summary(data)
    data["source"] = {
        "name": f"Yahoo Finance ({snap.ticker})",
        "url": f"https://finance.yahoo.com/quote/{snap.ticker}",
    }
    return data


@app.get("/api/commodities")
async def get_commodities() -> dict[str, Any]:
    """Nifty 50, USD/INR, gold, silver and Brent crude with 1-day changes."""
    keys = list(market.MACRO_TICKERS)
    results = await asyncio.gather(
        *(asyncio.to_thread(market.fetch_quote, market.MACRO_TICKERS[k][1]) for k in keys),
        return_exceptions=True,
    )
    quotes: dict[str, dict[str, Any]] = {}
    for key, res in zip(keys, results, strict=True):
        if isinstance(res, BaseException):
            log.warning("Quote fetch failed for %s: %s", key, res)
            continue
        quotes[key] = res
    if not quotes:
        raise HTTPException(status_code=502, detail=UPSTREAM_ERROR)
    assets = market.build_macro_assets(quotes)
    return {
        "assets": assets,
        "ai_prompt": prompts.macro_summary(assets),
        "source": {"name": "Yahoo Finance", "url": "https://finance.yahoo.com/markets/commodities/"},
    }


@app.get("/api/crisis")
async def get_crisis() -> dict[str, Any]:
    """Latest macro / geopolitical headlines plus a crisis-scan prompt."""
    try:
        headlines = await asyncio.to_thread(news.fetch_headlines)
    except Exception:
        log.exception("News fetch failed")
        raise HTTPException(status_code=502, detail="News feed is unavailable right now.") from None
    return {
        "news": headlines,
        "ai_prompt": prompts.crisis_scan(headlines) if headlines else None,
        "markers": {"crisis": prompts.CRISIS_MARKER, "no_crisis": prompts.NO_CRISIS_MARKER},
        "source": {"name": "Google News", "url": news.BROWSE_URL},
    }


# Static frontend last, so /api routes take precedence. Resolved from this file,
# so the app works no matter which directory uvicorn is started from.
app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
