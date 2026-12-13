"""FastAPI app: JSON API under /api, static frontend at /."""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai, config, market, news, prompts

logging.basicConfig(level=config.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("stocksense")

app = FastAPI(title="StockSense India API", version="2.0.0")

if config.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

UPSTREAM_ERROR = "Market data provider is unavailable right now. Please try again shortly."

Period = Annotated[str, Query(pattern="^(" + "|".join(config.ALLOWED_PERIODS) + ")$")]
Ticker = Annotated[str, Path(pattern=config.TICKER_PATTERN)]
Language = Annotated[str, Query(pattern="^(" + "|".join(prompts.LANGUAGES) + ")$")]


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


async def _stock_snapshot(ticker: str, period: str) -> dict[str, Any]:
    try:
        snap = await asyncio.to_thread(market.get_stock_snapshot, ticker, period)
    except Exception:
        log.exception("Stock fetch failed for %s (%s)", ticker, period)
        raise HTTPException(status_code=502, detail=UPSTREAM_ERROR) from None
    if snap is None:
        raise HTTPException(status_code=404, detail=f"No price data found for '{ticker.upper()}'.")
    return snap.to_dict()


@app.get("/api/stock/{ticker}")
async def get_stock(ticker: Ticker, period: Period = "1mo") -> dict[str, Any]:
    """Price history and 52-week range for one stock.

    Works for Indian (.NS / .BO) and global tickers. A bare symbol like RELIANCE
    is tried as-is first and then on NSE.
    """
    data = await _stock_snapshot(ticker, period)
    snap_ticker = data["ticker"]
    data["source"] = {
        "name": f"Yahoo Finance ({snap_ticker})",
        "url": f"https://finance.yahoo.com/quote/{snap_ticker}",
    }
    return data


async def _macro_assets() -> list[dict[str, Any]]:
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
    return market.build_macro_assets(quotes)


@app.get("/api/commodities")
async def get_commodities() -> dict[str, Any]:
    """Nifty 50, USD/INR, gold, silver and Brent crude with 1-day changes."""
    return {
        "assets": await _macro_assets(),
        "source": {"name": "Yahoo Finance", "url": "https://finance.yahoo.com/markets/commodities/"},
    }


async def _headlines() -> list[dict[str, Any]]:
    try:
        return await asyncio.to_thread(news.fetch_headlines)
    except Exception:
        log.exception("News fetch failed")
        raise HTTPException(status_code=502, detail="News feed is unavailable right now.") from None


@app.get("/api/crisis")
async def get_crisis() -> dict[str, Any]:
    """Latest macro / geopolitical headlines."""
    return {"news": await _headlines(), "source": {"name": "Google News", "url": news.BROWSE_URL}}


# ---------------------------------------------------------------------------
# AI explanations. The server builds every prompt; the key never leaves it.
# ---------------------------------------------------------------------------


def _client_ip(request: Request) -> str:
    # Render (like most hosts) puts the visitor's address first in X-Forwarded-For.
    forwarded = request.headers.get("x-forwarded-for", "")
    return forwarded.split(",")[0].strip() or (request.client.host if request.client else "unknown")


async def _explain(request: Request, prompt: str) -> dict[str, Any]:
    try:
        ai.check_visitor(_client_ip(request))
        text = await asyncio.to_thread(ai.complete, prompt)
    except ai.AIUnavailableError as err:
        raise HTTPException(status_code=503, detail=str(err)) from None
    except ai.RateLimitedError as err:
        raise HTTPException(status_code=429, detail=str(err)) from None
    except ai.AIError as err:
        raise HTTPException(status_code=502, detail=str(err)) from None
    return {"text": text, "model": config.AI_MODEL_LABEL}


@app.get("/api/ai/status")
async def ai_status() -> dict[str, Any]:
    return {"enabled": ai.configured(), "model": config.AI_MODEL_LABEL}


@app.get("/api/ai/today")
async def explain_today(request: Request) -> dict[str, Any]:
    return await _explain(request, prompts.macro_summary(await _macro_assets()))


@app.get("/api/ai/news")
async def explain_news(request: Request) -> dict[str, Any]:
    headlines = await _headlines()
    if not headlines:
        return {"text": "", "model": config.AI_MODEL_LABEL, "crisis": None}
    result = await _explain(request, prompts.crisis_scan(headlines))
    crisis, body = prompts.parse_crisis(result["text"])
    return {**result, "text": body, "crisis": crisis}


@app.get("/api/ai/stock/{ticker}")
async def explain_stock(request: Request, ticker: Ticker, period: Period = "1mo", lang: Language = "english"):
    data = await _stock_snapshot(ticker, period)
    return await _explain(request, prompts.stock_summary(data, lang))


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=config.QUESTION_MAX_CHARS)
    period: str = Field(default="1mo", pattern="^(" + "|".join(config.ALLOWED_PERIODS) + ")$")
    lang: str = Field(default="english", pattern="^(" + "|".join(prompts.LANGUAGES) + ")$")


@app.post("/api/ai/ask/{ticker}")
async def ask_about_stock(request: Request, ticker: Ticker, body: Question) -> dict[str, Any]:
    data = await _stock_snapshot(ticker, body.period)
    return await _explain(request, prompts.stock_question(data, body.question.strip(), body.lang))


# Static frontend last, so /api routes take precedence. Resolved from this file,
# so the app works no matter which directory uvicorn is started from.
app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
