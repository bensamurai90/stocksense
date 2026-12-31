"""Market data: fetching from Yahoo (via yfinance) and the pure calculations on top.

Fetch functions are blocking and cached; call them from a worker thread.
Calculation functions are pure so they can be unit-tested without the network.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any

import pandas as pd
import yfinance as yf

from . import config
from .cache import ttl_cache

log = logging.getLogger(__name__)

TROY_OUNCE_GRAMS = 31.1034768

CURRENCY_SYMBOLS = {
    "INR": "₹",
    "USD": "$",
    "EUR": "€",
    "GBP": "£",
    "JPY": "¥",
    "CNY": "¥",
    "KRW": "₩",
    "HKD": "HK$",
    "AUD": "A$",
    "CAD": "C$",
    "SGD": "S$",
}

PERIOD_LABELS = {
    "5d": "1 week",
    "1mo": "1 month",
    "3mo": "3 months",
    "6mo": "6 months",
    "1y": "1 year",
    "2y": "2 years",
    "5y": "5 years",
    "max": "all available history",
}


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def clean_number(value: Any, ndigits: int = 4) -> float | None:
    """Return a JSON-safe float, or None for missing / NaN / infinite values."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, ndigits)


def percent_change(start: Any, end: Any) -> float | None:
    s, e = clean_number(start, 10), clean_number(end, 10)
    if s is None or e is None or s == 0:
        return None
    return round((e - s) / s * 100, 4)


def currency_symbol(code: str | None) -> str:
    """'INR' -> '₹'. Unknown codes are shown as the code itself, e.g. 'CHF '."""
    if not code:
        return ""
    code = code.upper()
    return CURRENCY_SYMBOLS.get(code, f"{code} ")


def guess_currency(ticker: str) -> str | None:
    t = ticker.upper()
    if t.endswith((".NS", ".BO")) or t in {"^NSEI", "^BSESN", "^NSEBANK"}:
        return "INR"
    return None


def has_exchange_hint(ticker: str) -> bool:
    """True if the ticker already says where it trades (suffix, index, future, FX pair)."""
    return any(ch in ticker for ch in ".^=")


def closes(hist: pd.DataFrame | None) -> pd.Series:
    if hist is None or hist.empty or "Close" not in hist:
        return pd.Series(dtype=float)
    return hist["Close"].dropna()


def chart_points(hist: pd.DataFrame) -> list[dict[str, Any]]:
    return [{"time": idx.strftime("%Y-%m-%d"), "value": clean_number(v)} for idx, v in closes(hist).items()]


def year_range(hist_1y: pd.DataFrame | None) -> tuple[float | None, float | None]:
    """52-week high and low from a 1-year daily history (intraday highs/lows)."""
    if hist_1y is None or hist_1y.empty:
        return None, None
    high_col = hist_1y["High"] if "High" in hist_1y else hist_1y.get("Close")
    low_col = hist_1y["Low"] if "Low" in hist_1y else hist_1y.get("Close")
    if high_col is None or low_col is None:
        return None, None
    return clean_number(high_col.max()), clean_number(low_col.min())


# ---------------------------------------------------------------------------
# Upstream fetches (blocking, cached)
# ---------------------------------------------------------------------------


# yfinance keeps a small SQLite cache and Yahoo throttles bursts. Seven-plus parallel
# fetches on a cold start produced "database is locked" and HTTP 429s, so calls to
# Yahoo share a few slots and a brief error gets one retry.
YAHOO_SLOTS = threading.BoundedSemaphore(3)
TRANSIENT_ERRORS = ("database is locked", "too many requests", "429", "rate limit")


def yahoo_call(fn: Any, *args: Any, **kwargs: Any) -> Any:
    for attempt in (1, 2):
        with YAHOO_SLOTS:
            try:
                return fn(*args, **kwargs)
            except Exception as err:
                if attempt == 2 or not any(t in str(err).lower() for t in TRANSIENT_ERRORS):
                    raise
                log.info("Yahoo call hit a transient error (%s); retrying once", err)
        time.sleep(0.8)
    raise AssertionError("unreachable")


@ttl_cache(config.CACHE_TTL_HISTORY)
def fetch_history(ticker: str, period: str) -> pd.DataFrame:
    return yahoo_call(lambda: yf.Ticker(ticker).history(period=period))


@ttl_cache(config.CACHE_TTL_HISTORY)
def fetch_currency(ticker: str) -> str | None:
    try:
        return yahoo_call(lambda: yf.Ticker(ticker).fast_info.currency)
    except Exception:  # yfinance raises a variety of errors for odd tickers
        log.info("Could not read currency for %s", ticker, exc_info=True)
        return None


@ttl_cache(config.CACHE_TTL_SEARCH)
def search_symbols(query: str) -> list[dict[str, str]]:
    url = "https://query2.finance.yahoo.com/v1/finance/search?" + urllib.parse.urlencode(
        {"q": query, "quotesCount": 8, "newsCount": 0}
    )
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=config.UPSTREAM_TIMEOUT_SECONDS) as resp:
        data = json.loads(resp.read().decode())
    results = []
    for item in data.get("quotes", []):
        symbol = item.get("symbol")
        name = item.get("longname") or item.get("shortname")
        if symbol and name:
            results.append({"symbol": symbol, "name": name, "exchange": item.get("exchDisp") or "—"})
    return results


# ---------------------------------------------------------------------------
# Stock snapshot
# ---------------------------------------------------------------------------


def resolve_ticker(ticker: str, period: str) -> tuple[str, pd.DataFrame]:
    """Find the listing a typed symbol refers to.

    A bare symbol (no suffix like .NS, no ^ or =) is tried on NSE first, since this is
    an India-first app and Yahoo errors (slowly) on bare Indian symbols like RELIANCE.
    If NSE has no data it falls back to the symbol as typed (AAPL, MSFT ...).
    """
    ticker = ticker.upper()
    if has_exchange_hint(ticker):
        return ticker, fetch_history(ticker, period)
    nse = f"{ticker}.NS"
    try:
        hist = fetch_history(nse, period)
    except Exception:
        hist = pd.DataFrame()
    if not closes(hist).empty:
        return nse, hist
    return ticker, fetch_history(ticker, period)


@dataclass
class StockSnapshot:
    ticker: str
    period: str
    currency: str | None
    current_price: float | None
    period_change_pct: float | None
    day_change_pct: float | None
    high_52w: float | None
    low_52w: float | None
    as_of: str
    chart: list[dict[str, Any]]

    def to_dict(self) -> dict[str, Any]:
        return {
            "ticker": self.ticker,
            "period": self.period,
            "period_label": PERIOD_LABELS.get(self.period, self.period),
            "currency": self.currency,
            "currency_symbol": currency_symbol(self.currency),
            "current_price": self.current_price,
            "period_change_pct": self.period_change_pct,
            "day_change_pct": self.day_change_pct,
            "high_52w": self.high_52w,
            "low_52w": self.low_52w,
            "as_of": self.as_of,
            "chart": self.chart,
        }


def build_snapshot(
    ticker: str, period: str, hist: pd.DataFrame, hist_1y: pd.DataFrame | None, currency: str | None
) -> StockSnapshot | None:
    c = closes(hist)
    if c.empty:
        return None
    high, low = year_range(hist_1y)
    return StockSnapshot(
        ticker=ticker,
        period=period,
        currency=currency or guess_currency(ticker),
        current_price=clean_number(c.iloc[-1]),
        period_change_pct=percent_change(c.iloc[0], c.iloc[-1]) if len(c) > 1 else None,
        day_change_pct=percent_change(c.iloc[-2], c.iloc[-1]) if len(c) > 1 else None,
        high_52w=high,
        low_52w=low,
        as_of=c.index[-1].strftime("%Y-%m-%d"),
        chart=chart_points(hist),
    )


def get_stock_snapshot(ticker: str, period: str) -> StockSnapshot | None:
    symbol, hist = resolve_ticker(ticker, period)
    if closes(hist).empty:
        return None
    hist_1y = hist if period == "1y" else fetch_history(symbol, "1y")
    return build_snapshot(symbol, period, hist, hist_1y, fetch_currency(symbol))


# ---------------------------------------------------------------------------
# Commodities & macro
# ---------------------------------------------------------------------------

# key -> (label, Yahoo ticker)
MACRO_TICKERS: dict[str, tuple[str, str]] = {
    "nifty": ("Nifty 50", "^NSEI"),
    "usdinr": ("USD/INR", "USDINR=X"),
    "gold": ("Gold", "GC=F"),
    "silver": ("Silver", "SI=F"),
    "brent": ("Brent crude", "BZ=F"),
    # World markets. They close at about 1:30-2:30 AM IST, so their latest close is
    # usually from the night before India's latest close; each row carries its own date.
    "sp500": ("S&P 500", "^GSPC"),
    "nasdaq100": ("Nasdaq-100", "^NDX"),
}

WORLD_KEYS = ("sp500", "nasdaq100")

INTL_PRICE_NOTE = (
    "International futures price converted to rupees. Indian market prices are higher "
    "because they include import duty and GST."
)


def fetch_quote(ticker: str) -> dict[str, Any]:
    """Latest close, 1-day change and a 1-month series of closes for a sparkline."""
    c = closes(fetch_history(ticker, "1mo"))
    if c.empty:
        return {"price": None, "change_pct": None, "as_of": None, "spark": []}
    return {
        "price": clean_number(c.iloc[-1]),
        "change_pct": percent_change(c.iloc[-2], c.iloc[-1]) if len(c) > 1 else None,
        "as_of": c.index[-1].strftime("%Y-%m-%d"),
        "spark": [clean_number(v) for v in c],
    }


def build_macro_assets(quotes: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Turn raw quotes into display-ready assets, converting gold and silver to INR.

    Gold (GC=F) and silver (SI=F) are quoted in USD per troy ounce. If USD/INR is
    missing we cannot convert, so those prices are reported as unavailable rather
    than shown in the wrong currency.
    """
    rate = quotes.get("usdinr", {}).get("price")

    def per_oz_to_inr(price: float | None, grams: float) -> float | None:
        if price is None or not rate:
            return None
        return clean_number(price / TROY_OUNCE_GRAMS * grams * rate, 2)

    def q(key: str) -> dict[str, Any]:
        return quotes.get(key) or {"price": None, "change_pct": None, "as_of": None, "spark": []}

    # The gold/silver % change is the change of the USD futures price. The rupee price
    # also moves with USD/INR, so change_basis says which one the number refers to.
    assets = [
        {
            "key": "nifty",
            "unit": "points",
            "prefix": "",
            "price": q("nifty")["price"],
            "change_pct": q("nifty")["change_pct"],
            "note": None,
        },
        {
            "key": "usdinr",
            "unit": "₹ per $1",
            "prefix": "₹",
            "price": q("usdinr")["price"],
            "change_pct": q("usdinr")["change_pct"],
            "note": None,
        },
        {
            "key": "gold",
            "unit": "per 10 g",
            "prefix": "₹",
            "price": per_oz_to_inr(q("gold")["price"], 10),
            "change_pct": q("gold")["change_pct"],
            "note": INTL_PRICE_NOTE,
        },
        {
            "key": "silver",
            "unit": "per 1 kg",
            "prefix": "₹",
            "price": per_oz_to_inr(q("silver")["price"], 1000),
            "change_pct": q("silver")["change_pct"],
            "note": INTL_PRICE_NOTE,
        },
        {
            "key": "brent",
            "unit": "per barrel",
            "prefix": "$",
            "price": q("brent")["price"],
            "change_pct": q("brent")["change_pct"],
            "note": None,
        },
        *(
            {
                "key": k,
                "unit": "points",
                "prefix": "",
                "price": q(k)["price"],
                "change_pct": q(k)["change_pct"],
                "note": None,
            }
            for k in WORLD_KEYS
        ),
    ]
    for a in assets:
        a["label"] = MACRO_TICKERS[a["key"]][0]
        a["group"] = "world" if a["key"] in WORLD_KEYS else "india"
        a["as_of"] = q(a["key"])["as_of"]
        # Sparkline: shape of the last month. Gold/silver use the USD price, which is
        # the series the 1-day change refers to as well.
        a["spark"] = q(a["key"]).get("spark", [])
        if a["key"] in ("gold", "silver"):
            a["change_basis"] = "USD price, 1 day"
        else:
            a["change_basis"] = "1 day"
    return assets
