"""Compare two stocks over the same window.

Pure calculations first (testable without the network), then the async builder that
fetches both stocks in parallel.

Fairness rules:
- Both stocks are measured over the same dates: the window starts on the later of the
  two first trading days, so a recent listing never gets compared against years of the
  other stock's history.
- Prices can be in different currencies, so the chart and returns are in % from the
  start of the window, never in price.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import date, timedelta
from typing import Any

from . import insights, market

log = logging.getLogger(__name__)

# Calendar days a period should cover, to tell when the shared history is shorter.
PERIOD_DAYS = {"5d": 7, "1mo": 31, "3mo": 92, "6mo": 183, "1y": 366, "2y": 731, "5y": 1827}
SHORT_HISTORY_SLACK_DAYS = 10

FUNDAMENTAL_KEYS = (
    "sector",
    "marketCap",
    "trailingPE",
    "priceToBook",
    "dividendRate",
    "profitMargins",
    "revenueGrowth",
    "beta",
)


class CompareError(Exception):
    """A problem the visitor can fix (unknown ticker, same stock twice). Message is user-safe."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def align(a: list[dict[str, Any]], b: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Trim two chart series so both start on the later of their first dates."""
    a = [p for p in a if p.get("value") is not None]
    b = [p for p in b if p.get("value") is not None]
    if not a or not b:
        return a, b
    start = max(a[0]["time"], b[0]["time"])
    return [p for p in a if p["time"] >= start], [p for p in b if p["time"] >= start]


def rebase(points: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """% change from the first point, for a chart that compares growth, not price."""
    if not points:
        return []
    base = points[0]["value"]
    return [{"time": p["time"], "value": round((p["value"] / base - 1) * 100, 2)} for p in points] if base else []


def window_stats(points: list[dict[str, Any]]) -> dict[str, Any]:
    """Return, typical daily move, best and worst day, and the deepest fall from a high."""
    v = [p["value"] for p in points]
    if len(v) < 2:
        return {}
    daily = [(b / a - 1) * 100 for a, b in zip(v, v[1:], strict=False) if a]
    peak, deepest = v[0], 0.0
    for x in v:
        peak = max(peak, x)
        deepest = min(deepest, (x / peak - 1) * 100)
    out: dict[str, Any] = {
        "return_pct": round((v[-1] / v[0] - 1) * 100, 2),
        "max_drawdown_pct": round(deepest, 2),
        "days": len(v),
    }
    if daily:
        out["typical_daily_move_pct"] = round(sum(abs(d) for d in daily) / len(daily), 2)
        out["best_day_pct"] = round(max(daily), 2)
        out["worst_day_pct"] = round(min(daily), 2)
        out["up_days_pct"] = round(sum(d > 0 for d in daily) / len(daily) * 100)
    return out


def window_info(period: str, start: str | None, end: str | None) -> dict[str, Any]:
    """The shared window, and whether it is shorter than the period that was asked for."""
    info: dict[str, Any] = {"start": start, "end": end, "short_history": False}
    days = PERIOD_DAYS.get(period)
    if start and end and days:
        expected = date.fromisoformat(end) - timedelta(days=days)
        if date.fromisoformat(start) > expected + timedelta(days=SHORT_HISTORY_SLACK_DAYS):
            info["short_history"] = True
    return info


def pick_fundamentals(f: dict[str, Any], price: float | None) -> dict[str, Any]:
    out = {k: f[k] for k in FUNDAMENTAL_KEYS if k in f}
    if "dividendRate" in out and price:
        out["dividend_yield_pct"] = round(out.pop("dividendRate") / price * 100, 2)
    else:
        out.pop("dividendRate", None)
    return out


# ---------------------------------------------------------------------------
# Builder
# ---------------------------------------------------------------------------


async def _safe(fn: Any, *args: Any, timeout: float | None = None, default: Any = None) -> Any:
    try:
        coro = asyncio.to_thread(fn, *args)
        return await (asyncio.wait_for(coro, timeout) if timeout else coro)
    except Exception as err:
        log.info("Compare piece %s failed for %s: %s", getattr(fn, "__name__", fn), args, err)
        return default


async def build(a: str, b: str, period: str) -> dict[str, Any]:
    if a.strip().upper() == b.strip().upper():
        raise CompareError("Pick two different stocks to compare.")
    snaps = await asyncio.gather(
        asyncio.to_thread(market.get_stock_snapshot, a, period),
        asyncio.to_thread(market.get_stock_snapshot, b, period),
        return_exceptions=True,
    )
    for typed, snap in zip((a, b), snaps, strict=True):
        if isinstance(snap, BaseException):
            log.warning("Compare fetch failed for %s: %s", typed, snap)
            raise CompareError("Market data provider is unavailable right now. Please try again shortly.", 502)
        if snap is None:
            raise CompareError(f"No price data found for '{typed.upper()}'.", 404)
    sa, sb = (s.to_dict() for s in snaps)
    if sa["ticker"] == sb["ticker"]:
        raise CompareError("Those are the same stock. Pick two different ones.")

    extras = await asyncio.gather(
        *(_safe(insights.fetch_name, s["ticker"], default={}) for s in (sa, sb)),
        *(
            _safe(insights.fetch_fundamentals, s["ticker"], timeout=insights.FUNDAMENTALS_TIMEOUT_SECONDS, default={})
            for s in (sa, sb)
        ),
    )
    names, funds = extras[:2], extras[2:]

    pa, pb = align(sa["chart"], sb["chart"])
    start = pa[0]["time"] if pa else None
    end = max(pa[-1]["time"], pb[-1]["time"]) if pa and pb else None

    stocks = []
    for s, pts, meta, f in zip((sa, sb), (pa, pb), names, funds, strict=True):
        stocks.append(
            {
                "ticker": s["ticker"],
                "name": (meta or {}).get("name") or s["ticker"],
                "currency": s["currency"],
                "currency_symbol": s["currency_symbol"],
                "price": s["current_price"],
                "as_of": s["as_of"],
                "day_change_pct": s["day_change_pct"],
                "high_52w": s["high_52w"],
                "low_52w": s["low_52w"],
                "stats": window_stats(pts),
                "fundamentals": pick_fundamentals(f or {}, s["current_price"]),
                "series": rebase(pts),
            }
        )
    return {
        "period": period,
        "period_label": sa["period_label"],
        "window": window_info(period, start, end),
        "same_currency": sa["currency"] == sb["currency"],
        "stocks": stocks,
    }
