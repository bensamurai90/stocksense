# 📈 SamjhoMarket

[![CI](https://github.com/bensamurai90/stocksense/actions/workflows/ci.yml/badge.svg)](https://github.com/bensamurai90/stocksense/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110%2B-teal)

A market dashboard for Indian retail investors. It shows indices, currencies, commodities and individual stocks, and uses an AI model (NVIDIA Nemotron 3.5 Super VL through [OpenRouter](https://openrouter.ai/)) to explain the numbers in plain English.

> ⚠️ **Not investment advice.** This is an educational project. Prices come from Yahoo Finance and may be delayed. AI summaries are generated from the numbers shown and can be wrong.

## Features

- **Today**: the day's close as a plain sentence ("The Nifty 50 closed at 24,211 points, up 1.85% on the day…"), then Nifty 50, USD/INR, gold (₹ per 10 g), silver (₹ per kg) and Brent crude, each with a 1-month sparkline and its 1-day change, plus an AI explanation.
- **Stocks**: price chart from 1 week to all-time; hover over it to see any day's price and the change since the start. A 52-week range bar shows where today's price sits, and plain stats cover the period: highest and lowest close, biggest one-day rise and fall, and the typical daily move. Then a plain-language AI chart summary, and an Ask AI chat (see below). Bare NSE symbols like `RELIANCE` work; use `.BO` for BSE and plain symbols like `AAPL` for global stocks.
- **News**: the latest macro and geopolitical headlines from Google News. The AI flags anything that looks like a major crisis and explains why it might matter.

On phones the tabs move to a bottom bar.

### Ask AI

A short conversation about one stock, with suggested questions to start. For each answer the server builds a fact sheet:

- **Price and trend** (from the daily price history): returns over 1 week to 1 year, position in the 52-week range, 50- and 200-day averages, RSI, volatility, the biggest fall from a peak, and the volume trend
- **Against the index**: the stock's 1-month and 1-year return next to the Nifty 50 (Indian stocks) or S&P 500 (US stocks)
- **Company news** from Google News for the past week, which the AI cites as [1], [2]. Cited articles are listed under each answer
- **Fundamentals** (P/E, market cap, margins, sector) when Yahoo provides them. Yahoo often refuses this data to cloud servers, so answers say when it's missing
- The last three questions and answers, so follow-ups work

Answers open with a one-line direct answer, then the numbers behind it. Model reasoning is switched off for every explanation: with it on, Nemotron sometimes spent the whole length allowance thinking. If an answer is ever cut off, the server asks again with more room, and as a last resort ends it at the last full sentence and says so.

### What the AI does and doesn't know

The AI only sees the fact sheet the server sends it. It has no access to filings, analyst reports or anything beyond that. Every prompt tells it to say so when a question needs information it doesn't have, and not to invent sources or causes. The Q&A section links to Yahoo Finance, TradingView and (for Indian stocks) Screener.in so you can check for yourself.

### About the gold and silver prices

These are COMEX futures prices (USD per troy ounce) converted at the current USD/INR rate. Indian market prices are higher because they include import duty and GST. Treat these numbers as the international benchmark, not what a jeweller will charge.

## Tech stack

| Layer | What |
| --- | --- |
| Backend | Python, FastAPI, `yfinance`, `feedparser` |
| Frontend | Plain HTML, CSS and JS (no build step), Lightweight Charts 4, marked + DOMPurify |
| Type | Anek and Tiro (Latin subsets), self-hosted under the SIL Open Font License |
| AI | NVIDIA Nemotron 3.5 Super VL via OpenRouter, called from the server |

### How the AI is wired

The server calls OpenRouter; the browser never sees the API key. The server builds every prompt from its own data, so the key can't be used as a general chatbot. The stock Q&A is the only free-text input: it's capped at 500 characters and the model is told to answer only about that stock's prices.

Spending guards: answers to identical prompts are cached for 15 minutes, each visitor gets 30 AI requests per 10 minutes, and the whole site makes at most 300 OpenRouter calls an hour. All three are configurable. Reasoning is switched off, since the answers are short. At about $0.10 / $0.40 per million input / output tokens, a typical explanation costs well under a hundredth of a cent. Set a credit limit on your OpenRouter key anyway.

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

For AI explanations, copy [`.env.example`](.env.example) to `.env`, add your OpenRouter key, and start the server with `uvicorn main:app --reload --port 8501 --env-file .env`. Without a key the dashboard still works; the AI panels say explanations aren't set up. `.env` is git-ignored: never commit a key.

### Deploying on Render

`render.yaml` describes the service. After creating it, open the service's **Environment** tab and add `OPENROUTER_API_KEY`. Render keeps it secret and redeploys.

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
  styles.css   Design tokens and components (colour and type rules are at the top)
  fonts/       Self-hosted woff2 files and their licences
tests/         pytest suite; upstream calls are faked, so it runs offline
main.py        Shim so `uvicorn main:app` keeps working
```

## API

| Endpoint | Returns |
| --- | --- |
| `GET /api/health` | `{"status": "ok"}` |
| `GET /api/stock/{ticker}?period=1mo` | Price history, 1-day and period change, 52-week range. `period` is one of `5d 1mo 3mo 6mo 1y 2y 5y max`. |
| `GET /api/commodities` | Nifty 50, USD/INR, gold, silver, Brent with 1-day change and a 1-month sparkline |
| `GET /api/crisis` | Headlines from the past two days, newest first |
| `GET /api/search?q=tata` | Ticker suggestions for autocomplete |
| `GET /api/ai/today` | AI explanation of the market snapshot |
| `GET /api/ai/news` | AI reading of the headlines, plus `crisis` (a short title or `null`) |
| `GET /api/ai/stock/{ticker}?period=1mo` | AI chart summary, plus the news `sources` it cites |
| `POST /api/ai/ask/{ticker}` | Body `{"question": "...", "period": "1mo", "history": [{"question": "...", "answer": "..."}]}` (last 3 turns). Returns `text`, cited `sources` and what context was `used` |
| `GET /api/ai/status` | Whether AI is configured, and the model name |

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
- OpenRouter model IDs can be retired. If explanations start failing, set `OPENROUTER_MODEL` to another model.
