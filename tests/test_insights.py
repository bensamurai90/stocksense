import math

import pandas as pd
import pytest

from app import insights, prompts
from tests.conftest import make_history


def test_rsi_all_gains_is_100():
    assert insights.rsi(pd.Series(range(1, 40), dtype=float)) == 100.0


def test_rsi_known_value_range():
    up_down = pd.Series([100 + (i % 2) * 2 - (i // 2) * 0.1 for i in range(60)], dtype=float)
    value = insights.rsi(up_down)
    assert 0 < value < 100


def test_rsi_too_short():
    assert insights.rsi(pd.Series([1.0, 2.0, 3.0])) is None


def test_technicals_returns_trend_and_drawdown():
    # Rises 100 -> 150, falls to 120, recovers to 135 over 250 trading days
    closes = (
        [100 + i * 0.5 for i in range(101)]
        + [150 - i * 0.3 for i in range(1, 101)]
        + [120 + i * 0.3 for i in range(1, 50)]
    )
    t = insights.technicals(make_history(closes))
    assert t["returns"]["1 year"] == pytest.approx((closes[-1] - 100) / 100 * 100, abs=0.01)
    assert t["returns"]["1 week"] == pytest.approx((closes[-1] - closes[-6]) / closes[-6] * 100, abs=0.01)
    assert t["max_drawdown"]["pct"] == pytest.approx(-20.0, abs=0.1)
    assert t["sma50"] is not None and t["sma200"] is not None
    assert 0 <= t["rsi14"] <= 100
    assert t["volatility_annual_pct"] > 0


def test_technicals_short_history_skips_long_windows():
    t = insights.technicals(make_history([100, 101, 102, 103, 104, 105, 106]))
    assert "1 year" not in t["returns"] and "sma200" not in t
    assert t["returns"]["1 week"] is not None


def test_technicals_ignores_nan():
    t = insights.technicals(make_history([100, math.nan, 102] * 10))
    assert t["returns"]  # no crash, values computed on clean closes


def test_benchmark_comparison():
    s = make_history([100 + i for i in range(250)])
    b = make_history([1000 + i for i in range(250)])
    out = insights.benchmark_comparison(s, b, "Nifty 50")
    assert out["name"] == "Nifty 50"
    assert out["1 year"]["stock"] > out["1 year"]["index"]


@pytest.mark.parametrize(
    "name,ticker,expected",
    [
        ("Reliance Industries Limited", "RELIANCE.NS", '"Reliance Industries"'),
        ("Apple Inc.", "AAPL", '"Apple"'),
        (None, "TCS.NS", "TCS"),
    ],
)
def test_news_query(name, ticker, expected):
    assert insights.news_query(name, ticker).startswith(expected)


def test_pick_fundamentals_drops_missing_and_trims_summary():
    out = insights.pick_fundamentals({"trailingPE": 24.5, "beta": float("nan"), "longBusinessSummary": "x" * 900})
    assert out["trailingPE"] == 24.5 and "beta" not in out
    assert len(out["summary"]) == 501


def test_context_text_formats_fundamentals():
    snap = {
        "ticker": "X.NS",
        "currency": "INR",
        "currency_symbol": "₹",
        "as_of": "2026-12-11",
        "current_price": 100.0,
        "day_change_pct": 1.0,
        "period_change_pct": 2.0,
        "period_label": "1 month",
        "high_52w": 120.0,
        "low_52w": 80.0,
    }
    text = prompts.stock_context(
        snap, {"fundamentals": {"marketCap": 1.7e13, "dividendRate": 5.5, "profitMargins": 0.08}}
    )
    assert "Market cap: ₹17.00 trillion" in text
    assert "Dividend yield: 5.50% (₹5.50 a share a year)" in text
    assert "Profit margin: 8.0%" in text
    assert "50% of the way from low to high" in text
    assert "Recent news: none found" in text


def test_missing_fundamentals_framed_as_tool_limit():
    snap = {
        "ticker": "X.NS",
        "currency": "INR",
        "currency_symbol": "₹",
        "as_of": "2026-12-11",
        "current_price": 100.0,
        "day_change_pct": 1.0,
        "period_change_pct": 2.0,
        "period_label": "1 month",
        "high_52w": 120.0,
        "low_52w": 80.0,
    }
    q = prompts.stock_question(snap, {}, "What should I watch?")
    assert "a data-access limit of SamjhoMarket, not a fact about the company" in q
    assert "never present it as a risk" in q


class TestMacroPrompt:
    @staticmethod
    def asset(key, label, change, spark):
        return {
            "key": key,
            "label": label,
            "price": 1.0,
            "change_pct": change,
            "spark": spark,
            "prefix": "",
            "unit": "",
        }

    def test_size_of_move(self):
        from app.prompts import size_of_move

        assert size_of_move(0.1, 1.0) == "a quieter day than usual"
        assert size_of_move(-1.0, 1.0) == "a normal-sized move"
        assert size_of_move(2.0, 1.0) == "bigger than usual"
        assert size_of_move(-3.0, 1.0) == "unusually large"
        assert size_of_move(None, 1.0).startswith("can't tell")
        assert size_of_move(1.0, None).startswith("can't tell")

    def test_context_typical_move_month_change_and_rupee_terms(self):
        from app.prompts import macro_context

        flat = [100, 101, 100, 101, 100, 101]  # ~1% a day
        ctx = {
            c["key"]: c
            for c in macro_context(
                [
                    self.asset("usdinr", "USD/INR", 1.0, flat),
                    self.asset("gold", "Gold", 2.0, flat),
                ]
            )
        }
        assert round(ctx["gold"]["typical"], 1) == 1.0
        assert round(ctx["gold"]["month"], 2) == 1.0
        assert round(ctx["gold"]["rupee_terms"], 2) == 3.02  # (1.02 * 1.01 - 1)
        assert ctx["usdinr"]["rupee_terms"] is None
        assert ctx["gold"]["size"] == "bigger than usual"

    def test_short_history_is_not_judged(self):
        from app.prompts import macro_context

        (c,) = macro_context([self.asset("nifty", "Nifty 50", 0.5, [100, 100.5])])
        assert c["typical"] is None and c["size"].startswith("can't tell")

    def test_prompt_hides_price_levels_and_asks_for_meaning(self):
        from app.prompts import macro_summary

        a = self.asset("nifty", "Nifty 50", 0.31, [25000, 25100, 24950, 25050, 25120, 25156])
        a["price"] = 25156.35
        p = macro_summary([a])
        assert "25,156" not in p and "25156" not in p
        assert "Do not state prices" in p
        assert "**The main story:**" in p and "**What it means for you:**" in p and "**How big is this?:**" in p
        assert "typical daily move" in p and "Not investment advice." in p


def test_rupee_direction_words():
    from app.prompts import rupee_direction

    assert rupee_direction(0.03) == "the rupee was roughly unchanged"
    assert rupee_direction(0.25) == "the rupee was weaker"
    assert rupee_direction(-0.25) == "the rupee was stronger"


def test_macro_prompt_groups_world_markets_with_dates_and_timing_rule():
    from app import market
    from app.prompts import macro_summary

    q = {
        "nifty": {"price": 25000.0, "change_pct": 0.5, "as_of": "2026-12-31", "spark": [1, 2, 3, 4, 5, 6]},
        "nasdaq100": {"price": 25500.0, "change_pct": -1.1, "as_of": "2026-12-30", "spark": [1, 2, 3, 4, 5, 6]},
    }
    p = macro_summary(market.build_macro_assets(q))
    assert p.index("India and commodities:") < p.index("World markets (US):")
    assert "Nasdaq-100 (latest close 2026-12-30)" in p
    assert "Nifty 50 (latest close 2026-12-31)" in p
    assert "Never say a US move caused an Indian move unless the dates allow it" in p
