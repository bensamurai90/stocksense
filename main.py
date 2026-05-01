import os
import json
import urllib.request
import urllib.parse
from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
import yfinance as yf
import feedparser
import asyncio

app = FastAPI(title="StockSense India API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# API Routes
def fetch_search_data(req):
    with urllib.request.urlopen(req, timeout=5) as response:
        return json.loads(response.read().decode())

@app.get("/api/search")
async def search_tickers(q: str = ""):
    if not q:
        return []
    url = f"https://query2.finance.yahoo.com/v1/finance/search?q={urllib.parse.quote(q)}&quotesCount=8&newsCount=0"
    req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    try:
        data = await asyncio.to_thread(fetch_search_data, req)
        quotes = data.get('quotes', [])
        suggestions = []
        for item in quotes:
            if 'symbol' in item and ('shortname' in item or 'longname' in item):
                suggestions.append({
                    "symbol": item['symbol'],
                    "name": item.get('longname', item.get('shortname', '')),
                    "exchange": item.get('exchDisp', 'Unknown')
                })
        return suggestions
    except Exception as e:
        print(f"Search API Error: {e}")
        return []

def fetch_stock_info_and_history(ticker_symbol, period):
    stock = yf.Ticker(ticker_symbol)
    hist = stock.history(period=period)
    
    if hist.empty and '.' not in ticker_symbol:
        ticker_symbol = f"{ticker_symbol}.NS"
        stock = yf.Ticker(ticker_symbol)
        hist = stock.history(period=period)
        
    info = {}
    if not hist.empty:
        try:
            fi = stock.fast_info
            info['fiftyTwoWeekHigh'] = fi.get('yearHigh', 'N/A')
            info['fiftyTwoWeekLow'] = fi.get('yearLow', 'N/A')
            info['currency'] = fi.get('currency', 'INR' if ('.NS' in ticker_symbol or '.BO' in ticker_symbol) else 'USD')
        except Exception:
            info = stock.info
    return ticker_symbol, hist, info

@app.get("/api/stock/{ticker}")
async def get_stock_data(ticker: str, period: str = "1mo"):
    """
    Fetch OHLCV + chart explanation.
    Supports both Indian (.NS, .BO) and Global (AAPL, TSLA, etc.) tickers.
    """
    _ticker = ticker.upper()
    
    try:
        _ticker, hist, info = await asyncio.to_thread(fetch_stock_info_and_history, _ticker, period)

        if hist.empty:
            raise HTTPException(status_code=404, detail="Stock not found or no data")
            
        current_price = hist['Close'].iloc[-1]
        prev_price = hist['Close'].iloc[0]
        pct_change = ((current_price - prev_price) / prev_price) * 100
        
        high_52 = info.get('fiftyTwoWeekHigh', 'N/A')
        low_52 = info.get('fiftyTwoWeekLow', 'N/A')
        currency = info.get('currency', 'INR' if ('.NS' in _ticker or '.BO' in _ticker) else 'USD')
        symbol = '₹' if currency == 'INR' else '$'
        market_type = "Indian" if currency == 'INR' else "Global"

        prompt = f"""You are an International stock market analyst explaining {market_type} charts to a complete beginner.
Stock: {_ticker} | Timeframe: {period}
Price: {symbol}{current_price:.2f} | Change: {pct_change:.2f}% | Trend: {'Up' if pct_change > 0 else 'Down'}
52W High: {symbol}{high_52} | 52W Low: {symbol}{low_52}

In 3 sentences: What is the chart showing? Is this concerning or encouraging? What should a careful beginner watch next?
No jargon.
⚠️ Not investment advice.
"""
        # Format historical data for frontend charts
        chart_data = []
        for index, row in hist.iterrows():
            chart_data.append({
                "time": index.strftime('%Y-%m-%d'),
                "value": row['Close']
            })

        return {
            "ticker": _ticker,
            "current_price": current_price,
            "change_pct": pct_change,
            "high_52": high_52,
            "low_52": low_52,
            "currency": currency,
            "currency_symbol": symbol,
            "chart": chart_data,
            "ai_prompt": prompt,
            "source": {
                "name": f"Yahoo Finance ({_ticker})",
                "url": f"https://finance.yahoo.com/quote/{_ticker}"
            }
        }
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/commodities")
async def get_commodities():
    """Gold, Silver, Oil, USD/INR plus daily outlook"""
    assets = {
        "Gold (10g)": "GC=F",
        "Silver (1kg)": "SI=F",
        "Oil (Brent)": "BZ=F",
        "USD/INR": "USDINR=X",
        "Nifty 50": "^NSEI"
    }
    
    def fetch_commodity_history(ticker):
        return yf.Ticker(ticker).history(period="5d")

    results = {}
    try:
        for name, ticker in assets.items():
            hist = await asyncio.to_thread(fetch_commodity_history, ticker)
            if not hist.empty:
                curr = hist['Close'].iloc[-1]
                prev = hist['Close'].iloc[0]
                pct = ((curr - prev) / prev) * 100
                results[name] = {"price": float(curr), "change": float(pct)}
            else:
                results[name] = {"price": 0.0, "change": 0.0}

        # Conversion logic for Gold (10g) and Silver (1kg) in INR
        rate = results['USD/INR']['price']
        if rate:
            # Gold: GC=F is USD per Troy Ounce (31.1035 grams)
            results['Gold (10g)']['price'] = (results['Gold (10g)']['price'] / 3.11035) * rate
            # Silver: SI=F is USD per Troy Ounce (0.0311 kg)
            results['Silver (1kg)']['price'] = (results['Silver (1kg)']['price'] / 0.0311035) * rate

        prompt = f"""Explain today's international commodity situation to a retail investor.

Gold (10g): ₹{results['Gold (10g)']['price']:.2f} | Change: {results['Gold (10g)']['change']:.2f}%
Silver (1kg): ₹{results['Silver (1kg)']['price']:.2f} | Change: {results['Silver (1kg)']['change']:.2f}%
Crude Oil (Brent): ${results['Oil (Brent)']['price']:.2f} | Change: {results['Oil (Brent)']['change']:.2f}%
USD/INR: {results['USD/INR']['price']:.2f}
Nifty 50: {results['Nifty 50']['price']:.2f}

3-4 sentences: Why are these prices moving? What does it mean for households and investors globally? Should a cautious investor be worried or is this normal?
⚠️ Not investment advice."""

        return {
            "assets": results,
            "ai_prompt": prompt,
            "source": {
                "name": "Yahoo Finance (Commodities)",
                "url": "https://finance.yahoo.com/commodities"
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

@app.get("/api/crisis")
async def get_crisis_alerts():
    """Scrapes Reuters news to check if there's any active crisis"""
    try:
        # Simple RSS fetch
        feed = await asyncio.to_thread(feedparser.parse, 'https://news.google.com/rss/search?q=india+war+oil+economy+RBI+crisis&hl=en-IN&gl=IN')
        
        events = []
        # Just take top 3 latest
        for entry in feed.entries[:3]:
            events.append({
                "title": entry.title,
                "source": getattr(entry, 'source', {}).get('title', 'News Source'),
                "link": entry.link,
                "published": getattr(entry, 'published', '')
            })
            
        titles_str = " | ".join([e["title"] for e in events])
            
        prompt = f"""A batch of top news is affecting international markets. Based on these headlines:
{titles_str}

Is there a major macroeconomic or geopolitical crisis happening based ONLY on these headlines? 
If YES, output exactly "CRISIS_DETECTED: [short 5 word description]". Then output a 2-sentence explanation of what happened and why international investors should care.
If NO, output exactly "NO_CRISIS". Then output a brief summary of general market events."""

        return {
            "news": events,
            "ai_prompt": prompt,
            "source": {
                "name": "Google News RSS",
                "url": "https://news.google.com/search?q=india+war+oil+economy+RBI+crisis&hl=en-IN&gl=IN"
            }
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))

# Mount static frontend
app.mount("/", StaticFiles(directory="frontend", html=True), name="frontend")
