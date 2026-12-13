"""Shared fixtures. Tests never touch the network: every upstream call is faked."""

from __future__ import annotations

import math

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app import insights, market, news
from app.main import app


def make_history(closes: list[float], start: str = "2026-01-01", highs=None, lows=None) -> pd.DataFrame:
    idx = pd.date_range(start, periods=len(closes), freq="B", tz="Asia/Kolkata")
    highs = highs if highs is not None else [c * 1.01 if not math.isnan(c) else c for c in closes]
    lows = lows if lows is not None else [c * 0.99 if not math.isnan(c) else c for c in closes]
    return pd.DataFrame({"Open": closes, "High": highs, "Low": lows, "Close": closes, "Volume": 1000}, index=idx)


EMPTY = pd.DataFrame()


@pytest.fixture
def fake_market(monkeypatch):
    """Install a fake Yahoo. Tests add entries to histories[(ticker, period)]."""
    histories: dict[tuple[str, str], pd.DataFrame] = {}
    currencies: dict[str, str] = {}
    calls: list[tuple[str, str]] = []

    def fetch_history(ticker, period):
        calls.append((ticker, period))
        value = histories.get((ticker, period), EMPTY)
        if isinstance(value, Exception):
            raise value
        return value

    names: dict[str, dict] = {}
    fundamentals: dict[str, dict] = {}
    company_news: list[dict] = []
    monkeypatch.setattr(market, "fetch_history", fetch_history)
    monkeypatch.setattr(market, "fetch_currency", lambda t: currencies.get(t))
    monkeypatch.setattr(insights, "fetch_name", lambda t: names.get(t, {}))
    monkeypatch.setattr(insights, "fetch_fundamentals", lambda t: fundamentals.get(t, {}))
    monkeypatch.setattr(news, "fetch_company_headlines", lambda q, limit=5: list(company_news))
    return type(
        "FakeMarket",
        (),
        {
            "histories": histories,
            "currencies": currencies,
            "calls": calls,
            "names": names,
            "fundamentals": fundamentals,
            "company_news": company_news,
        },
    )


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    """Fail loudly if any test forgets to fake an upstream call."""

    def boom(*args, **kwargs):
        raise AssertionError("Test tried to reach the network")

    monkeypatch.setattr(market.urllib.request, "urlopen", boom)
    monkeypatch.setattr(news.urllib.request, "urlopen", boom)
    monkeypatch.setattr(market.yf, "Ticker", boom)
