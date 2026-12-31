import math

import pytest

from app import market
from tests.conftest import make_history


class TestCleanNumber:
    @pytest.mark.parametrize("value", [None, math.nan, math.inf, -math.inf, "abc"])
    def test_missing_values_become_none(self, value):
        assert market.clean_number(value) is None

    def test_rounds(self):
        assert market.clean_number(1.234567, 2) == 1.23


class TestPercentChange:
    def test_basic(self):
        assert market.percent_change(100, 110) == pytest.approx(10.0)

    def test_zero_start_is_none(self):
        assert market.percent_change(0, 10) is None

    def test_nan_is_none(self):
        assert market.percent_change(math.nan, 10) is None


class TestCurrency:
    @pytest.mark.parametrize("code,symbol", [("INR", "₹"), ("usd", "$"), ("EUR", "€"), ("GBP", "£")])
    def test_known(self, code, symbol):
        assert market.currency_symbol(code) == symbol

    def test_unknown_shows_code_not_dollar(self):
        assert market.currency_symbol("CHF") == "CHF "

    def test_none(self):
        assert market.currency_symbol(None) == ""

    @pytest.mark.parametrize("ticker", ["TCS.NS", "TCS.BO", "^NSEI"])
    def test_guess_inr(self, ticker):
        assert market.guess_currency(ticker) == "INR"

    def test_guess_unknown(self):
        assert market.guess_currency("AAPL") is None


class TestBuildSnapshot:
    def test_changes_and_range(self):
        hist = make_history([100, 102, 101, 110])
        year = make_history([90, 120, 95], highs=[91, 125, 96], lows=[80, 110, 94])
        s = market.build_snapshot("X.NS", "1mo", hist, year, None)
        assert s.current_price == 110
        assert s.period_change_pct == pytest.approx(10.0)
        assert s.day_change_pct == pytest.approx((110 - 101) / 101 * 100, abs=1e-3)
        assert (s.high_52w, s.low_52w) == (125, 80)
        assert s.currency == "INR"  # guessed from the .NS suffix
        assert len(s.chart) == 4

    def test_nan_rows_are_dropped(self):
        hist = make_history([100, math.nan, 105, math.nan])
        s = market.build_snapshot("X", "1mo", hist, None, "USD")
        assert s.current_price == 105
        assert [p["value"] for p in s.chart] == [100, 105]
        assert s.high_52w is None

    def test_single_point_has_no_change(self):
        s = market.build_snapshot("X", "5d", make_history([100]), None, "USD")
        assert s.period_change_pct is None and s.day_change_pct is None

    def test_empty_returns_none(self):
        assert market.build_snapshot("X", "1mo", make_history([math.nan]), None, "USD") is None


class TestResolveTicker:
    def test_falls_back_to_nse(self, fake_market):
        fake_market.histories[("RELIANCE.NS", "1mo")] = make_history([1, 2])
        symbol, _ = market.resolve_ticker("reliance", "1mo")
        assert symbol == "RELIANCE.NS"

    def test_nse_tried_first_for_bare_symbols(self, fake_market):
        fake_market.histories[("RELIANCE.NS", "1mo")] = make_history([1, 2])
        market.resolve_ticker("RELIANCE", "1mo")
        assert fake_market.calls == [("RELIANCE.NS", "1mo")]  # no failing bare-symbol lookup first

    def test_global_ticker_falls_back_to_symbol_as_typed(self, fake_market):
        fake_market.histories[("AAPL", "1mo")] = make_history([1, 2])
        symbol, _ = market.resolve_ticker("AAPL", "1mo")
        assert symbol == "AAPL"

    def test_no_fallback_when_exchange_given(self, fake_market):
        symbol, hist = market.resolve_ticker("NOPE.BO", "1mo")
        assert symbol == "NOPE.BO" and hist.empty
        assert ("NOPE.BO.NS", "1mo") not in fake_market.calls

    def test_nse_error_falls_back_to_symbol_as_typed(self, fake_market):
        fake_market.histories[("MSFT.NS", "1mo")] = RuntimeError("yahoo hiccup")
        fake_market.histories[("MSFT", "1mo")] = make_history([1, 2])
        assert market.resolve_ticker("MSFT", "1mo")[0] == "MSFT"


class TestMacroAssets:
    def quotes(self, **overrides):
        base = {
            "nifty": {"price": 24000.0, "change_pct": 0.5, "as_of": "2026-12-11"},
            "usdinr": {"price": 85.0, "change_pct": -0.1, "as_of": "2026-12-11"},
            "gold": {"price": 2000.0, "change_pct": 1.0, "as_of": "2026-12-11"},
            "silver": {"price": 25.0, "change_pct": -2.0, "as_of": "2026-12-11"},
            "brent": {"price": 75.0, "change_pct": 0.0, "as_of": "2026-12-11"},
        }
        base.update(overrides)
        return base

    def by_key(self, assets):
        return {a["key"]: a for a in assets}

    def test_gold_and_silver_converted_to_inr(self):
        a = self.by_key(market.build_macro_assets(self.quotes()))
        # 2000 USD/oz -> per gram 2000/31.1034768, x10 g, x85 INR/USD
        assert a["gold"]["price"] == pytest.approx(2000 / 31.1034768 * 10 * 85, abs=0.01)
        assert a["silver"]["price"] == pytest.approx(25 / 31.1034768 * 1000 * 85, abs=0.01)
        assert a["gold"]["prefix"] == "₹"
        assert "import duty" in a["gold"]["note"]

    def test_missing_fx_rate_means_no_rupee_price(self):
        q = self.quotes(usdinr={"price": None, "change_pct": None, "as_of": None})
        a = self.by_key(market.build_macro_assets(q))
        assert a["gold"]["price"] is None  # never show a USD number with a ₹ sign
        assert a["brent"]["price"] == 75.0

    def test_missing_asset_does_not_crash(self):
        q = self.quotes()
        del q["silver"]
        a = self.by_key(market.build_macro_assets(q))
        assert a["silver"]["price"] is None

    def test_fetch_quote_uses_last_two_closes(self, fake_market):
        fake_market.histories[("GC=F", "1mo")] = make_history([100, 101, 102, 104])
        q = market.fetch_quote("GC=F")
        assert q["price"] == 104
        assert q["change_pct"] == pytest.approx((104 - 102) / 102 * 100, abs=1e-3)


def test_fetch_quote_includes_sparkline_without_nans(fake_market):
    import math as _m

    fake_market.histories[("BZ=F", "1mo")] = make_history([70, _m.nan, 72, 71])
    q = market.fetch_quote("BZ=F")
    assert q["spark"] == [70, 72, 71]
    assets = {a["key"]: a for a in market.build_macro_assets({"brent": q})}
    assert assets["brent"]["spark"] == [70, 72, 71]
    assert assets["gold"]["spark"] == []


def test_world_markets_are_points_with_their_own_dates():
    q = {
        "nifty": {"price": 25000.0, "change_pct": 0.5, "as_of": "2026-12-31"},
        "sp500": {"price": 6900.0, "change_pct": -0.4, "as_of": "2026-12-30"},
        "nasdaq100": {"price": 25500.0, "change_pct": -1.1, "as_of": "2026-12-30"},
    }
    a = {x["key"]: x for x in market.build_macro_assets(q)}
    assert market.MACRO_TICKERS["sp500"][1] == "^GSPC" and market.MACRO_TICKERS["nasdaq100"][1] == "^NDX"
    assert a["sp500"]["group"] == a["nasdaq100"]["group"] == "world"
    assert a["nifty"]["group"] == a["gold"]["group"] == "india"
    assert a["sp500"]["prefix"] == "" and a["sp500"]["unit"] == "points"
    assert a["nasdaq100"]["as_of"] == "2026-12-30" and a["nifty"]["as_of"] == "2026-12-31"
    keys = [x["key"] for x in market.build_macro_assets(q)]
    assert keys[-2:] == ["sp500", "nasdaq100"]  # world rows come after India's


def test_yahoo_call_retries_once_on_transient_errors(monkeypatch):
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    calls = []

    def flaky():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("database is locked")
        return "ok"

    assert market.yahoo_call(flaky) == "ok" and len(calls) == 2


def test_yahoo_call_does_not_retry_real_errors(monkeypatch):
    monkeypatch.setattr(market.time, "sleep", lambda s: None)
    calls = []

    def broken():
        calls.append(1)
        raise ValueError("no such ticker")

    with pytest.raises(ValueError):
        market.yahoo_call(broken)
    assert len(calls) == 1
