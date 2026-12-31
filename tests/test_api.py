import math
from datetime import datetime, timezone
from types import SimpleNamespace

import feedparser

from app import market, news, prompts
from tests.conftest import make_history


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_frontend_served(client):
    res = client.get("/")
    assert res.status_code == 200
    assert "SamjhoMarket" in res.text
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
        assert "ai_prompt" not in body  # prompts stay on the server now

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
        for ticker in ("^NSEI", "USDINR=X", "GC=F", "SI=F", "BZ=F", "^GSPC", "^NDX"):
            fake_market.histories[(ticker, "1mo")] = make_history([100, 101])
        body = client.get("/api/commodities").json()
        keys = [a["key"] for a in body["assets"]]
        assert keys == ["nifty", "usdinr", "gold", "silver", "brent", "sp500", "nasdaq100"]
        assert [a["group"] for a in body["assets"]].count("world") == 2
        assert all(a["change_basis"] for a in body["assets"])
        assert "import duty" in next(a for a in body["assets"] if a["key"] == "gold")["note"]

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
<item><title>Rupee slips past 92 - Example Wire</title><link>https://example.com/fx</link>
<pubDate>Sat, 12 Dec 2026 09:00:00 GMT</pubDate><source url="https://w.com">Example Wire</source></item>
<item><title>RBI holds rates - Example News</title><link>https://example.com/a</link>
<pubDate>Fri, 11 Dec 2026 10:00:00 GMT</pubDate><source url="https://x.com">Example News</source></item>
<item><title>Bad link item</title><link>javascript:alert(1)</link><pubDate>Sat, 12 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Iran war oil shock (April story)</title><link>https://example.com/old</link>
<pubDate>Tue, 07 Apr 2026 07:00:00 GMT</pubDate></item>
<item><title>Undated item</title><link>https://example.com/b</link></item>
<item><title>Sensex hits record</title><link>https://example.com/c</link>
<pubDate>Sun, 13 Dec 2026 06:30:00 GMT</pubDate></item>
</channel></rss>"""

NOW = datetime(2026, 12, 13, 18, 0, tzinfo=timezone.utc)


class TestNews:
    def parse(self, **kw):
        return news.parse_entries(feedparser.parse(RSS), limit=kw.pop("limit", 10), now=NOW, **kw)

    def test_newest_first_and_old_or_undated_dropped(self):
        assert [i["title"] for i in self.parse(max_age_hours=72)] == [
            "Sensex hits record",
            "Rupee slips past 92",
            "RBI holds rates",
        ]

    def test_age_window(self):
        assert [i["title"] for i in self.parse(max_age_hours=36)] == ["Sensex hits record", "Rupee slips past 92"]

    def test_source_suffix_removed_from_title(self):
        item = next(i for i in self.parse() if i["link"].endswith("/a"))
        assert item["title"] == "RBI holds rates" and item["source"] == "Example News"
        assert item["published"].startswith("2026-12-11T10:00:00")

    def test_limit_keeps_newest(self):
        assert [i["title"] for i in self.parse(limit=1)] == ["Sensex hits record"]

    def test_near_duplicates_skipped(self):
        seen = [news._words("Canada, India agree to slash or eliminate most tariffs")]
        assert news.is_near_duplicate("Canada, India to slash or eliminate most tariffs", seen)
        assert not news.is_near_duplicate("Costlier food set to keep India's retail inflation above 6%", seen)

    def test_reworded_syndicated_story_is_duplicate(self):
        seen = [news._words("Canada, India conclude CEPA talks to reduce tariffs on over 95% of trade")]
        assert news.is_near_duplicate("Canada, India clinch trade deal to cut tariffs", seen)

    def test_plural_and_singular_match(self):
        seen = [news._words("Canada, India agree to slash tariffs: PM")]
        assert news.is_near_duplicate("Canada, India clinch trade deal with farm tariff concessions", seen)

    def test_pipe_source_suffix_removed(self):
        assert news._clean_title("Trade deal signed | Gulf Times - Gulf Times", "Gulf Times") == "Trade deal signed"

    def test_different_stories_on_same_topic_are_kept(self):
        seen = [news._words("RBI issues framework for responsible adoption of AI in financial sector")]
        assert not news.is_near_duplicate("RBI keeps repo rate unchanged, cuts inflation forecast", seen)

    def test_feed_url_asks_for_recent_stories(self):
        assert "when%3A2d" in news.FEED_URL
        assert "OR" in news.FEED_URL
        assert "box+office" in news.FEED_URL

    def test_crisis_prompt_has_dates_and_ages(self):
        items = self.parse()
        prompt = prompts.crisis_scan(items, now=NOW)
        assert "Today is 13 December 2026" in prompt
        assert "1. Sensex hits record (Unknown source, 11 hours ago)" in prompt
        assert "(Example News, 2 days ago)" in prompt

    def test_crisis_endpoint(self, client, monkeypatch):
        monkeypatch.setattr(news, "fetch_headlines", lambda: self.parse(limit=5))
        body = client.get("/api/crisis").json()
        assert len(body["news"]) == 3
        assert "ai_prompt" not in body

    def test_crisis_endpoint_no_headlines(self, client, monkeypatch):
        monkeypatch.setattr(news, "fetch_headlines", lambda: [])
        body = client.get("/api/crisis").json()
        assert body["news"] == []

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


def test_redirect_to_new_address(monkeypatch):
    import importlib

    from fastapi.testclient import TestClient

    import app.config as cfg
    import app.main as main_mod

    monkeypatch.setenv("REDIRECT_TO", "https://samjhomarket.onrender.com/")
    importlib.reload(cfg)
    importlib.reload(main_mod)
    try:
        c = TestClient(main_mod.app, follow_redirects=False)
        res = c.get("/?v=2")
        assert res.status_code == 301
        assert res.headers["location"] == "https://samjhomarket.onrender.com/?v=2"
        assert c.get("/api/stock/TCS").headers["location"] == "https://samjhomarket.onrender.com/api/stock/TCS"
        assert c.get("/api/health").json() == {"status": "ok"}
    finally:
        monkeypatch.delenv("REDIRECT_TO")
        importlib.reload(cfg)
        importlib.reload(main_mod)


def test_no_redirect_by_default(client):
    assert client.get("/", follow_redirects=False).status_code == 200
