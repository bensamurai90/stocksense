"""Prompts sent (by the browser, through Puter.js) to Claude.

Design rule for every prompt here: the model only knows what we put in the
prompt. It has no live news, filings or analyst reports, so it is told to say
when a question needs information it was not given, and never to name sources
it did not receive. That keeps the dashboard from showing confident, made-up
explanations to beginners.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

GROUNDING_RULES = """Rules:
- Use only the data given above. You do not have news, company filings, analyst reports or any other live information.
- Do not invent reasons, events or sources. If you mention a possible cause, label it clearly as a general possibility, not a fact.
- Write for a beginner. No jargon; if a term is unavoidable, explain it in a few words.
- End with: "Not investment advice."
"""

CRISIS_MARKER = "CRISIS_DETECTED"
NO_CRISIS_MARKER = "NO_CRISIS"


def _fmt(value: float | None, prefix: str = "", suffix: str = "", digits: int = 2) -> str:
    if value is None:
        return "not available"
    return f"{prefix}{value:,.{digits}f}{suffix}"


def _pct(value: float | None) -> str:
    return "not available" if value is None else f"{value:+.2f}%"


def stock_summary(s: dict[str, Any]) -> str:
    sym = s["currency_symbol"]
    return f"""You are explaining a stock price chart to a complete beginner.

Data (from Yahoo Finance, last close {s["as_of"]}):
- Stock: {s["ticker"]}
- Last close: {_fmt(s["current_price"], sym)}
- Change over the chart period ({s["period_label"]}): {_pct(s["period_change_pct"])}
- Change on the last trading day: {_pct(s["day_change_pct"])}
- 52-week high: {_fmt(s["high_52w"], sym)}
- 52-week low: {_fmt(s["low_52w"], sym)}

In 3 short sentences: what does the chart show, where is the price relative to its 52-week range, and what could a careful beginner keep an eye on next?

{GROUNDING_RULES}"""


def macro_summary(assets: list[dict[str, Any]]) -> str:
    lines = []
    for a in assets:
        price = _fmt(a["price"], a["prefix"]) + (f" {a['unit']}" if a["price"] is not None else "")
        lines.append(f"- {a['label']}: {price} | 1-day change: {_pct(a['change_pct'])}")
    data = "\n".join(lines)
    return f"""Explain today's market snapshot to an Indian retail investor.

Data (from Yahoo Finance; gold and silver are international prices converted to rupees, excluding Indian import duty and GST):
{data}

In 3-4 sentences: describe what moved and by how much, what moves like these usually mean for Indian households and investors, and whether these are large or ordinary daily moves.

{GROUNDING_RULES}"""


def _age(published: str | None, now: datetime) -> str:
    if not published:
        return "date unknown"
    hours = int((now - datetime.fromisoformat(published)).total_seconds() // 3600)
    if hours < 1:
        return "under an hour ago"
    return f"{hours} hour{'s' if hours != 1 else ''} ago" if hours < 48 else f"{hours // 24} days ago"


def crisis_scan(headlines: list[dict[str, Any]], now: datetime | None = None) -> str:
    now = now or datetime.now(timezone.utc)
    numbered = "\n".join(
        f"{i}. {h['title']} ({h['source']}, {_age(h.get('published'), now)})" for i, h in enumerate(headlines, 1)
    )
    return f"""Today is {now:%d %B %Y}. Here are the newest headlines from the past few days, from a Google News search for Indian economic, market and geopolitical news:
{numbered}

Based ONLY on these headlines, is there a major macroeconomic or geopolitical crisis that could affect Indian investors?

Answer format:
- The first line must be exactly "{CRISIS_MARKER}: <five-word description>" or exactly "{NO_CRISIS_MARKER}".
- Then 2-3 sentences: what the headlines say and why an Indian retail investor might care. Refer to headlines by their number.

{GROUNDING_RULES}"""
