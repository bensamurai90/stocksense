# 📈 StockSense India

[![CI](https://github.com/bensamurai90/stocksense/actions/workflows/ci.yml/badge.svg)](https://github.com/bensamurai90/stocksense/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-teal)

A market dashboard for Indian retail investors. It shows indices, currencies, commodities and individual stocks, and uses Claude (through [Puter.js](https://docs.puter.com/)) to explain the numbers in plain English or Hindi.

> ⚠️ **Not investment advice.** This is an educational project. Prices come from Yahoo Finance and may be delayed. AI summaries are generated from the numbers shown and can be wrong.

## Features

- **Market overview**: Nifty 50, USD/INR, gold and Brent crude with 1-day changes, plus an AI summary.
- **Crisis intelligence**: latest macro and geopolitical headlines from Google News. The AI flags anything that looks like a major crisis and explains why it might matter.
- **Commodities**: gold (₹ per 10 g) and silver (₹ per kg), converted from international futures prices, plus Brent crude.
- **Stock deep dive**: interactive chart (1W to all-time), 52-week range, a plain-language chart summary, and Q&A about the stock. Bare NSE symbols like `RELIANCE` work; use `.BO` for BSE and plain symbols like `AAPL` for global stocks.

### What the AI does and doesn't know

The AI only sees the prices and headlines the dashboard sends it. It has no live news, company filings or analyst reports. Every prompt tells it to say so when a question needs information it doesn't have, and not to invent sources or causes. The Q&A section links to Yahoo Finance, TradingView and (for Indian stocks) Screener.in so you can check for yourself.

### About the gold and silver prices

These are COMEX futures prices (USD per troy ounce) converted at the current USD/INR rate. Indian market prices are higher because they include import duty and GST. Treat these numbers as the international benchmark, not what a jeweller will charge.

## Tech stack

| Layer | What |
| --- | --- |
| Backend | Python, FastAPI, `yfinance`, `feedparser` |
| Frontend | Plain HTML/JS, Tailwind (Play CDN), Lightweight Charts 4, marked + DOMPurify |
| AI | Claude via Puter.js, called from the browser |

Puter.js uses a "user-pays" model: each visitor's AI usage goes on their own Puter account, and Puter may ask them to sign in. So the site owner needs no API key and pays nothing for AI. The model picker in the sidebar lists Claude models that Puter currently offers.

## Getting started

```bash
git clone https://github.com/bensamurai90/stocksense.git
cd stocksense
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn main:app --reload --port 8501
```

Open <http://127.0.0.1:8501>.

No API keys are needed. Optional settings (cache times, CORS origins, log level) are listed in [`.env.example`](.env.example). Copy it to `.env` and start the server with `--env-file .env`.

## Project layout

```
app/
  main.py      FastAPI routes; serves the frontend at /
  market.py    Yahoo Finance fetching and the pure price calculations
  news.py      Google News RSS fetching and parsing
  prompts.py   Prompts sent to Claude, with grounding rules
  cache.py     Thread-safe TTL cache, so we don't hammer Yahoo
  config.py    Settings and constants
frontend/
  index.html   Layout
  app.js       All browser logic
  styles.css
tests/         pytest suite; upstream calls are faked, so it runs offline
main.py        Shim so `uvicorn main:app` keeps working
```

## API

| Endpoint | Returns |
| --- | --- |
| `GET /api/health` | `{"status": "ok"}` |
| `GET /api/stock/{ticker}?period=1mo` | Price history, 1-day and period change, 52-week range, AI prompt. `period` is one of `5d 1mo 3mo 6mo 1y 2y 5y max`. |
| `GET /api/commodities` | Nifty 50, USD/INR, gold, silver, Brent with 1-day change and an AI prompt |
| `GET /api/crisis` | Latest headlines and a crisis-scan prompt |
| `GET /api/search?q=tata` | Ticker suggestions for autocomplete |

Interactive docs are at `/docs` while the server is running.

## Development

```bash
pip install -r requirements-dev.txt
pytest          # runs offline; Yahoo and Google News are faked
ruff check .    # lint
ruff format .   # format
```

CI runs lint and tests on Python 3.10 and 3.13 for every push and pull request.

The frontend loads pinned library versions from jsDelivr with [subresource integrity](https://developer.mozilla.org/en-US/docs/Web/Security/Subresource_Integrity) hashes. If you upgrade a library, update its `integrity` attribute too:

```bash
curl -sL <url> | openssl dgst -sha384 -binary | base64
```

## Known limitations

- Yahoo Finance has no official public API. `yfinance` can break when Yahoo changes things, and heavy use can get rate-limited (responses are cached to reduce this).
- Tailwind's Play CDN compiles CSS in the browser. That's fine here; a production build would use the Tailwind CLI.
- Puter model names change over time. If a model stops working, pick another in the sidebar.
