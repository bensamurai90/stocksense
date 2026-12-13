import math
from types import SimpleNamespace

import feedparser

from app import market, news, prompts
from tests.conftest import make_history


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_frontend_served(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "StockSense" in res.text
    assert client.get("/app.js").status_code == 200


class TestStockEndpoint:
    def test_success(self, client, fake_market):
        fake_market.histories[("RELIANCE.NS", "1mo")] = make_history([100, 105, 110])
        fake_market.histories[("RELIANCE.NS", "1y")] = make_history([90, 120])
        fake_market.currencies["RELIANCE.NS"] = "INR"
        body = client.get("/api/stock/RELIANCE").json()
        assert body["ticker"] == "RELIANCE.NS"
        assert body["currency_symbol"] == "₹"
        assert body["period_label"] == "1 month"
        assert body["source"]["url"].endswith("RELIANCE.NS")
        assert "Not investment advice" in body["ai_prompt"]
        assert "do not have news" in body["ai_prompt"].lower()

    def test_nan_prices_do_not_500(self, client, fake_market):
        fake_market.histories[("AAPL", "1mo")] = make_history([100, math.nan, 102])
        res = client.get("/api/stock/AAPL")
        assert res.status_code == 200
        assert res.json()["chart"][-1]["value"] == 102

    def test_not_found(self, client, fake_market):
        res = client.get("/api/stock/ZZZZ")
        assert res.status_code == 404
        assert "ZZZZ" in res.json()["detail"]

    def test_upstream_error_is_502_without_leaking_details(self, client, fake_market):
        fake_market.histories[("AAPL.US", "1mo")] = RuntimeError("secret internal path /home/x")
        res = client.get("/api/stock/AAPL.US")
        assert res.status_code == 502
        assert "secret" not in res.text

    def test_rejects_unknown_period(self, client):
        assert client.get("/api/stock/TCS?period=10y").status_code == 422

    def test_rejects_bad_ticker(self, client):
        assert client.get("/api/stock/bad%20ticker").status_code == 422

    def test_one_year_history_reused_for_1y_period(self, client, fake_market):
        fake_market.histories[("MSFT", "1y")] = make_history([1, 2, 3])
        client.get("/api/stock/MSFT?period=1y")
        assert fake_market.calls.count(("MSFT", "1y")) == 1


class TestCommoditiesEndpoint:
    def test_shape(self, client, fake_market):
        for ticker in ("^NSEI", "USDINR=X", "GC=F", "SI=F", "BZ=F"):
            fake_market.histories[(ticker, "1mo")] = make_history([100, 101])
        body = client.get("/api/commodities").json()
        keys = [a["key"] for a in body["assets"]]
        assert keys == ["nifty", "usdinr", "gold", "silver", "brent"]
        assert all(a["change_basis"] for a in body["assets"])
        assert "import duty" in body["ai_prompt"]

    def test_partial_failure_still_returns(self, client, fake_market):
        fake_market.histories[("^NSEI", "1mo")] = make_history([100, 101])
        fake_market.histories[("GC=F", "1mo")] = RuntimeError("down")
        body = client.get("/api/commodities").json()
        gold = next(a for a in body["assets"] if a["key"] == "gold")
        assert gold["price"] is None

    def test_everything_down_is_502(self, client, fake_market, monkeypatch):
        monkeypatch.setattr(market, "fetch_quote", lambda t: (_ for _ in ()).throw(RuntimeError("down")))
        assert client.get("/api/commodities").status_code == 502


RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>t</title>
<item><title>RBI holds rates</title><link>https://example.com/a</link>
<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate><source url="https://x.com">Example News</source></item>
<item><title>Bad link item</title><link>javascript:alert(1)</link></item>
<item><title>Oil jumps</title><link>https://example.com/b</link></item>
</channel></rss>"""


class TestNews:
    def test_parse_entries_filters_unsafe_links(self):
        items = news.parse_entries(feedparser.parse(RSS), limit=5)
        assert [i["title"] for i in items] == ["RBI holds rates", "Oil jumps"]
        assert items[0]["source"] == "Example News"
        assert items[0]["published"].startswith("2026-12-11T10:00:00")
        assert items[1]["published"] is None

    def test_parse_entries_limit(self):
        assert len(news.parse_entries(feedparser.parse(RSS), limit=1)) == 1

    def test_crisis_endpoint(self, client, monkeypatch):
        monkeypatch.setattr(news, "fetch_headlines", lambda: news.parse_entries(feedparser.parse(RSS), 5))
        body = client.get("/api/crisis").json()
        assert len(body["news"]) == 2
        assert prompts.CRISIS_MARKER in body["ai_prompt"]
        assert "1. RBI holds rates" in body["ai_prompt"]
        assert body["markers"] == {"crisis": "CRISIS_DETECTED", "no_crisis": "NO_CRISIS"}

    def test_crisis_endpoint_no_headlines(self, client, monkeypatch):
        monkeypatch.setattr(news, "fetch_headlines", lambda: [])
        body = client.get("/api/crisis").json()
        assert body["news"] == [] and body["ai_prompt"] is None

    def test_crisis_endpoint_feed_down(self, client, monkeypatch):
        def down():
            raise OSError("timeout")

        monkeypatch.setattr(news, "fetch_headlines", down)
        assert client.get("/api/crisis").status_code == 502


class TestSearch:
    def test_empty_query(self, client):
        assert client.get("/api/search?q=").json() == []

    def test_results(self, client, monkeypatch):
        monkeypatch.setattr(
            market, "search_symbols", lambda q: [{"symbol": "TCS.NS", "name": "TCS", "exchange": "NSE"}]
        )
        assert client.get("/api/search?q=tcs").json()[0]["symbol"] == "TCS.NS"

    def test_failure_returns_empty(self, client, monkeypatch):
        def fail(q):
            raise OSError("down")

        monkeypatch.setattr(market, "search_symbols", fail)
        assert client.get("/api/search?q=tcs").json() == []

    def test_search_symbols_parses_yahoo_payload(self, monkeypatch):
        payload = (
            b'{"quotes": [{"symbol": "TCS.NS", "longname": "Tata Consultancy", "exchDisp": "NSE"},'
            b' {"symbol": "NONAME"}]}'
        )

        class Resp(SimpleNamespace):
            def read(self):
                return payload

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        market.search_symbols.cache_clear()
        monkeypatch.setattr(market.urllib.request, "urlopen", lambda req, timeout: Resp())
        assert market.search_symbols("tcs") == [{"symbol": "TCS.NS", "name": "Tata Consultancy", "exchange": "NSE"}]
