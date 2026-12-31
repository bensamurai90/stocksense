"""FastAPI app: JSON API under /api, static frontend at /."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import ai, compare, config, insights, market, news, prompts

logging.basicConfig(level=config.LOG_LEVEL, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("samjhomarket")

app = FastAPI(title="SamjhoMarket API", version="2.0.0")

if config.CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.CORS_ORIGINS,
        allow_methods=["GET", "POST"],
        allow_headers=["*"],
    )

if re.fullmatch(r"https://[A-Za-z0-9.-]+", config.REDIRECT_TO):

    @app.middleware("http")
    async def redirect_to_new_address(request: Request, call_next):
        # Health checks still answer here so Render keeps the old service up for the redirect.
        if request.url.path == "/api/health":
            return await call_next(request)
        target = config.REDIRECT_TO + request.url.path
        if request.url.query:
            target += "?" + request.url.query
        return RedirectResponse(target, status_code=301)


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
    is tried on NSE first, then as typed (AAPL).
    """
    data = await _stock_snapshot(ticker, period)
    snap_ticker = data["ticker"]
    try:
        data["name"] = (await asyncio.to_thread(insights.fetch_name, snap_ticker)).get("name")
    except Exception:
        data["name"] = None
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


async def _explain(request: Request, prompt: str, **kwargs: Any) -> dict[str, Any]:
    # A cached answer costs nothing, so it doesn't count against the visitor's limit.
    cached, text = ai.complete.peek(prompt, **kwargs)
    if cached:
        return {"text": text, "model": config.AI_MODEL_LABEL}
    try:
        ai.check_visitor(_client_ip(request))
        text = await asyncio.to_thread(ai.complete, prompt, **kwargs)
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


def _cited_sources(text: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The news items the answer actually cites as [n], in citation order."""
    cited = []
    for n in dict.fromkeys(int(m) for m in re.findall(r"\[(\d{1,2})\]", text)):
        if 1 <= n <= len(items):
            cited.append({"n": n, **items[n - 1]})
    return cited


@app.get("/api/ai/stock/{ticker}")
async def explain_stock(request: Request, ticker: Ticker, period: Period = "1mo") -> dict[str, Any]:
    data = await _stock_snapshot(ticker, period)
    ctx = await insights.build_context(data)
    result = await _explain(request, prompts.stock_summary(data, ctx))
    return {**result, "sources": _cited_sources(result["text"], ctx["news"])}


class Turn(BaseModel):
    question: str = Field(max_length=config.QUESTION_MAX_CHARS)
    answer: str = Field(max_length=4000)


class Question(BaseModel):
    question: str = Field(min_length=2, max_length=config.QUESTION_MAX_CHARS)
    period: str = Field(default="1mo", pattern="^(" + "|".join(config.ALLOWED_PERIODS) + ")$")
    history: list[Turn] = Field(default_factory=list, max_length=6)


@app.post("/api/ai/ask/{ticker}")
async def ask_about_stock(request: Request, ticker: Ticker, body: Question) -> dict[str, Any]:
    """Answer a question about one stock using prices, trend stats, fundamentals (if available) and news."""
    data = await _stock_snapshot(ticker, body.period)
    ctx = await insights.build_context(data)
    history = [{"question": t.question.strip(), "answer": t.answer.strip()[:1500]} for t in body.history[-3:]]
    prompt = prompts.stock_question(data, ctx, body.question.strip(), history)
    result = await _explain(request, prompt, max_tokens=config.AI_ASK_MAX_TOKENS)
    return {
        **result,
        "sources": _cited_sources(result["text"], ctx["news"]),
        "used": {
            "news": len(ctx["news"]),
            "fundamentals": bool(ctx["fundamentals"]),
            "benchmark": (ctx["benchmark"] or {}).get("name"),
        },
    }


class MarketQuestion(BaseModel):
    question: str = Field(min_length=2, max_length=config.QUESTION_MAX_CHARS)
    history: list[Turn] = Field(default_factory=list, max_length=6)


@app.post("/api/ai/ask-market")
async def ask_about_market(request: Request, body: MarketQuestion) -> dict[str, Any]:
    """Answer a question about today's markets from the Today-tab data and the News-tab headlines."""
    assets = await _macro_assets()
    try:
        headlines = await asyncio.to_thread(news.fetch_headlines)
    except Exception:
        log.warning("Headlines unavailable for a market question", exc_info=True)
        headlines = []
    history = [{"question": t.question.strip(), "answer": t.answer.strip()[:1500]} for t in body.history[-3:]]
    prompt = prompts.market_question(assets, headlines, body.question.strip(), history)
    result = await _explain(request, prompt, max_tokens=config.AI_ASK_MAX_TOKENS)
    return {**result, "sources": _cited_sources(result["text"], headlines)}


CompareTicker = Annotated[str, Query(pattern=config.TICKER_PATTERN)]


async def _comparison(a: str, b: str, period: str) -> dict[str, Any]:
    try:
        return await compare.build(a, b, period)
    except compare.CompareError as err:
        raise HTTPException(status_code=err.status, detail=str(err)) from None


@app.get("/api/compare")
async def compare_stocks(a: CompareTicker, b: CompareTicker, period: Period = "1y") -> dict[str, Any]:
    """Two stocks over the same window: % growth series, risk figures and fundamentals."""
    return await _comparison(a, b, period)


@app.get("/api/ai/compare")
async def explain_comparison(
    request: Request, a: CompareTicker, b: CompareTicker, period: Period = "1y"
) -> dict[str, Any]:
    cmp = await _comparison(a, b, period)
    return await _explain(request, prompts.compare_summary(cmp), max_tokens=config.AI_ASK_MAX_TOKENS)


# Static frontend last, so /api routes take precedence. Resolved from this file,
# so the app works no matter which directory uvicorn is started from.
app.mount("/", StaticFiles(directory=config.FRONTEND_DIR, html=True), name="frontend")
