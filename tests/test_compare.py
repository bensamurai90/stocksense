"""Compare two stocks: pure calculations, the endpoints and the AI prompt."""

from __future__ import annotations

import pytest

from app import ai, compare, config, prompts
from tests.conftest import make_history
from tests.test_ai import fresh_ai_state, reply  # noqa: F401  (autouse: fake key, fresh limits)


def pts(values, start_day=1):
    return [{"time": f"2026-01-{d:02d}", "value": v} for d, v in enumerate(values, start_day)]


class TestCalculations:
    def test_align_starts_both_on_the_later_first_day(self):
        a, b = compare.align(pts([1, 2, 3, 4, 5]), pts([10, 11, 12], start_day=3))
        assert a[0]["time"] == b[0]["time"] == "2026-01-03"
        assert [p["value"] for p in a] == [3, 4, 5]

    def test_rebase_is_percent_from_start(self):
        assert [p["value"] for p in compare.rebase(pts([200, 210, 180]))] == [0.0, 5.0, -10.0]

    def test_window_stats(self):
        st = compare.window_stats(pts([100, 110, 99, 105]))
        assert st["return_pct"] == 5.0
        assert st["best_day_pct"] == 10.0
        assert st["worst_day_pct"] == -10.0
        assert st["max_drawdown_pct"] == -10.0  # 110 -> 99
        assert st["up_days_pct"] == 67

    def test_window_flags_short_history(self):
        assert compare.window_info("1y", "2026-11-19", "2026-12-31")["short_history"] is True
        assert compare.window_info("1y", "2026-01-02", "2026-12-31")["short_history"] is False
        assert compare.window_info("max", "2026-11-19", "2026-12-31")["short_history"] is False

    def test_dividend_becomes_yield(self):
        f = compare.pick_fundamentals({"dividendRate": 5.0, "trailingPE": 20.0, "industry": "x"}, 250.0)
        assert f == {"trailingPE": 20.0, "dividend_yield_pct": 2.0}


@pytest.fixture
def two_stocks(fake_market):
    fake_market.histories[("TCS.NS", "1y")] = make_history([100, 102, 101, 105, 108])
    fake_market.histories[("INFY.NS", "1y")] = make_history([50, 49, 51, 50, 52])
    fake_market.currencies.update({"TCS.NS": "INR", "INFY.NS": "INR"})
    fake_market.names.update({"TCS.NS": {"name": "Tata Consultancy Services"}, "INFY.NS": {"name": "Infosys"}})
    fake_market.fundamentals["TCS.NS"] = {"trailingPE": 28.0, "profitMargins": 0.19}
    return fake_market


class TestEndpoints:
    def test_compare_shape(self, client, two_stocks):
        body = client.get("/api/compare", params={"a": "TCS", "b": "INFY", "period": "1y"}).json()
        a, b = body["stocks"]
        assert (a["ticker"], b["ticker"]) == ("TCS.NS", "INFY.NS")
        assert a["name"] == "Tata Consultancy Services"
        assert a["series"][0]["value"] == 0.0 and a["series"][-1]["value"] == 8.0
        assert b["stats"]["return_pct"] == 4.0
        assert a["fundamentals"]["trailingPE"] == 28.0 and b["fundamentals"] == {}
        assert body["same_currency"] is True

    def test_same_stock_twice_is_400(self, client, two_stocks):
        res = client.get("/api/compare", params={"a": "TCS", "b": "tcs"})
        assert res.status_code == 400 and "two different" in res.json()["detail"]
        res = client.get("/api/compare", params={"a": "TCS", "b": "TCS.NS"})
        assert res.status_code == 400

    def test_unknown_stock_is_404(self, client, two_stocks):
        res = client.get("/api/compare", params={"a": "TCS", "b": "NOPE"})
        assert res.status_code == 404 and "NOPE" in res.json()["detail"]

    def test_ai_compare_prompt(self, client, two_stocks, monkeypatch):
        seen = []
        monkeypatch.setattr(
            ai, "_post", lambda body: seen.append(body["messages"][1]["content"]) or reply("**In one line:** x")
        )
        res = client.get("/api/ai/compare", params={"a": "TCS", "b": "INFY", "period": "1y"})
        assert res.status_code == 200 and res.json()["model"] == config.AI_MODEL_LABEL
        p = seen[0]
        assert (
            "Tata Consultancy Services (Tata Consultancy Services, TCS.NS)" in p and "Infosys (Infosys, INFY.NS)" in p
        )
        assert 'Never "Stock A" or "Stock B"' in p and "Never compare their share prices" in p
        assert "**Price tags:**" in p  # TCS has fundamentals in this fake
        assert "Never say which stock is better" in p
        assert "P/E (trailing 12 months): 28.00" in p
        assert "Fundamentals: not available" in p  # Infosys has none in this fake


def test_prompt_flags_short_history_and_currency():
    cmp = {
        "period_label": "1 year",
        "window": {"start": "2026-11-19", "end": "2026-12-31", "short_history": True},
        "same_currency": False,
        "stocks": [
            {
                "name": n,
                "ticker": t,
                "currency": c,
                "currency_symbol": s,
                "price": 1.0,
                "as_of": "2026-12-31",
                "day_change_pct": 0.1,
                "stats": {"return_pct": 1.0},
                "fundamentals": {},
            }
            for n, t, c, s in (("Anthropic", "ANT", "USD", "$"), ("TCS", "TCS.NS", "INR", "₹"))
        ],
    }
    p = prompts.compare_summary(cmp)
    assert "**Price tags:**" not in p  # neither has fundamentals
    assert prompts.short_company_name({"name": "Anthropic, PBC", "ticker": "ANT"}) == "Anthropic"
    assert "shorter than the period asked for" in p
    assert "different currencies" in p
