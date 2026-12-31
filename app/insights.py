"""Extra context for AI explanations of a stock.

Everything here is computed from data we can fetch reliably (daily price
history from Yahoo's chart endpoint and Google News), plus best-effort
fundamentals that may be unavailable from some cloud servers. The AI is only
ever told what we actually have.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Any

import pandas as pd
import yfinance as yf

from . import config, market, news
from .cache import ttl_cache

log = logging.getLogger(__name__)

TRADING_DAYS = {"1 week": 5, "1 month": 21, "3 months": 63, "6 months": 126}
BENCHMARKS = {"INR": ("^NSEI", "Nifty 50"), "USD": ("^GSPC", "S&P 500")}
FUNDAMENTALS_TIMEOUT_SECONDS = 6

FUNDAMENTAL_FIELDS = {
    "sector": "Sector",
    "industry": "Industry",
    "marketCap": "Market cap",
    "trailingPE": "P/E (trailing 12 months)",
    "forwardPE": "P/E (forward)",
    "priceToBook": "Price to book",
    "dividendRate": "Dividend yield",  # shown as dividend per share / price, see prompts
    "beta": "Beta (vs market)",
    "profitMargins": "Profit margin",
    "revenueGrowth": "Revenue growth (year on year)",
    "earningsGrowth": "Earnings growth (year on year)",
    "returnOnEquity": "Return on equity",
    "debtToEquity": "Debt to equity",
}


# ---------------------------------------------------------------------------
# Pure calculations (unit-tested)
# ---------------------------------------------------------------------------


def rsi(series: pd.Series, period: int = 14) -> float | None:
    """Wilder's Relative Strength Index of the last close."""
    if len(series) <= period:
        return None
    delta = series.diff().dropna()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    last_gain, last_loss = gain.iloc[-1], loss.iloc[-1]
    if last_loss == 0:
        return 100.0
    return round(100 - 100 / (1 + last_gain / last_loss), 1)


def technicals(hist_1y: pd.DataFrame) -> dict[str, Any]:
    """Returns, trend, volatility, drawdown, momentum and volume from a 1-year daily history."""
    c = market.closes(hist_1y)
    if len(c) < 2:
        return {}
    last = float(c.iloc[-1])
    out: dict[str, Any] = {"returns": {}}
    for label, days in TRADING_DAYS.items():
        if len(c) > days:
            out["returns"][label] = market.percent_change(c.iloc[-1 - days], last)
    if len(c) >= 200:
        out["returns"]["1 year"] = market.percent_change(c.iloc[0], last)

    daily = c.pct_change().dropna()
    if len(daily) >= 20:
        out["volatility_annual_pct"] = round(float(daily.std()) * math.sqrt(252) * 100, 1)
        out["typical_daily_move_pct"] = round(float(daily.abs().mean()) * 100, 2)
        recent = daily.tail(21)
        out["up_days_last_month"] = f"{int((recent > 0).sum())} of {len(recent)}"

    drawdowns = c / c.cummax() - 1
    trough_at = drawdowns.idxmin()
    if drawdowns.min() < 0:
        peak_at = c.loc[:trough_at].idxmax()
        out["max_drawdown"] = {
            "pct": round(float(drawdowns.min()) * 100, 1),
            "peak_date": peak_at.strftime("%Y-%m-%d"),
            "trough_date": trough_at.strftime("%Y-%m-%d"),
        }

    for window in (50, 200):
        if len(c) >= window:
            avg = float(c.tail(window).mean())
            out[f"sma{window}"] = round(avg, 2)
            out[f"vs_sma{window}_pct"] = market.percent_change(avg, last)

    out["rsi14"] = rsi(c)

    if "Volume" in hist_1y:
        vol = hist_1y["Volume"].dropna()
        vol = vol[vol > 0]
        if len(vol) >= 63:
            out["volume_20d_vs_3m_pct"] = market.percent_change(vol.tail(63).mean(), vol.tail(20).mean())
    return out


def benchmark_comparison(stock_1y: pd.DataFrame, bench_1y: pd.DataFrame, bench_name: str) -> dict[str, Any]:
    s, b = market.closes(stock_1y), market.closes(bench_1y)
    if len(s) < 22 or len(b) < 22:
        return {}
    out: dict[str, Any] = {"name": bench_name}
    out["1 month"] = {
        "stock": market.percent_change(s.iloc[-22], s.iloc[-1]),
        "index": market.percent_change(b.iloc[-22], b.iloc[-1]),
    }
    if len(s) >= 200 and len(b) >= 200:
        out["1 year"] = {
            "stock": market.percent_change(s.iloc[0], s.iloc[-1]),
            "index": market.percent_change(b.iloc[0], b.iloc[-1]),
        }
    return out


_SUFFIX = re.compile(r"\b(limited|ltd\.?|inc\.?|incorporated|corporation|corp\.?|plc|co\.|company)\b", re.I)


def news_query(name: str | None, ticker: str) -> str:
    """Google News query for one company's recent stock news."""
    base = ticker.split(".")[0]
    core = _SUFFIX.sub("", name or "").strip(" ,.-") if name else ""
    subject = f'"{core}"' if core else base
    return f"{subject} (stock OR shares OR results OR profit OR revenue OR deal OR order)"


def pick_fundamentals(info: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for key in FUNDAMENTAL_FIELDS:
        value = info.get(key)
        if value is None or (isinstance(value, float) and math.isnan(value)):
            continue
        out[key] = value
    summary = (info.get("longBusinessSummary") or "").strip()
    if summary:
        out["summary"] = summary[:500] + ("…" if len(summary) > 500 else "")
    return out


# ---------------------------------------------------------------------------
# Fetches (blocking, cached)
# ---------------------------------------------------------------------------


@ttl_cache(config.CACHE_TTL_HISTORY)
def fetch_name(ticker: str) -> dict[str, Any]:
    try:
        meta = market.yahoo_call(lambda: yf.Ticker(ticker).history_metadata) or {}
    except Exception:
        log.info("No metadata for %s", ticker, exc_info=True)
        return {}
    return {
        "name": meta.get("longName") or meta.get("shortName"),
        "exchange": meta.get("fullExchangeName") or meta.get("exchangeName"),
    }


@ttl_cache(3600)
def fetch_fundamentals(ticker: str) -> dict[str, Any]:
    """Best effort: Yahoo's quote-summary endpoint often refuses cloud servers.

    Failures are cached as {} for an hour so a refusal doesn't slow every request.
    """
    try:
        return pick_fundamentals(market.yahoo_call(lambda: yf.Ticker(ticker).get_info()) or {})
    except Exception as err:
        log.info("Fundamentals unavailable for %s: %s", ticker, err)
        return {}


# ---------------------------------------------------------------------------
# Assemble
# ---------------------------------------------------------------------------


async def build_context(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Everything the AI gets about one stock, fetched in parallel."""
    ticker = snapshot["ticker"]
    bench = BENCHMARKS.get(snapshot.get("currency") or "")

    async def safe(fn, *args, timeout: float | None = None, default=None):
        try:
            coro = asyncio.to_thread(fn, *args)
            return await (asyncio.wait_for(coro, timeout) if timeout else coro)
        except Exception as err:
            log.info("Context piece %s failed for %s: %s", fn.__name__, ticker, err)
            return default

    hist_1y, meta, fundamentals, bench_1y = await asyncio.gather(
        safe(market.fetch_history, ticker, "1y", default=pd.DataFrame()),
        safe(fetch_name, ticker, default={}),
        safe(fetch_fundamentals, ticker, timeout=FUNDAMENTALS_TIMEOUT_SECONDS, default={}),
        safe(market.fetch_history, bench[0], "1y", default=pd.DataFrame()) if bench else asyncio.sleep(0),
    )
    name = (meta or {}).get("name")
    headlines = await safe(news.fetch_company_headlines, news_query(name, ticker), default=[])
    return {
        "name": name,
        "exchange": (meta or {}).get("exchange"),
        "technicals": technicals(hist_1y) if hist_1y is not None else {},
        "benchmark": benchmark_comparison(hist_1y, bench_1y, bench[1]) if bench and bench_1y is not None else {},
        "fundamentals": fundamentals or {},
        "news": headlines or [],
    }
