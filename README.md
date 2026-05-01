# 📈 StockSense India Dashboard

StockSense India is a modern, AI-powered stock market and commodities dashboard tailored for retail investors. It provides real-time market data, technical charts, and leverages Claude AI (via Puter.js) to translate complex financial charts and geopolitical news into simple, plain-language summaries.

![StockSense Dashboard](https://img.shields.io/badge/Status-Active-brightgreen)
![Python](https://img.shields.io/badge/Python-3.9+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.100+-teal.svg)

## 🚀 Features

*   **📊 Market Overview:** Live tracking of major indices (like Nifty 50) and currencies (USD/INR) with AI-generated market pulse summaries.
*   **🌍 Crisis Intelligence Engine:** Scrapes global news feeds to detect major macroeconomic or geopolitical risks and explains their potential impact on retail portfolios.
*   **🪙 Commodities Tracker:** Live pricing for Gold, Silver, and Crude Oil, converted into localized metrics (e.g., INR per 10g/1kg), paired with AI sentiment analysis.
*   **📈 Individual Stock Deep Dive:** 
    *   Interactive historical charts powered by TradingView's Lightweight Charts.
    *   Plain-language technical summaries of the chart trend.
    *   **Custom Q&A:** Ask Claude AI custom questions about any specific stock to synthesize information from various sources.

## 🛠️ Tech Stack

*   **Backend:** Python, FastAPI, `yfinance` (for market data), `feedparser` (for RSS news feeds).
*   **Frontend:** HTML5, TailwindCSS (for styling), Lightweight Charts v4 (for interactive charting).
*   **AI Integration:** `Puter.js` (seamlessly routes AI prompts to Claude Sonnet / Opus without requiring heavy backend API management).
*   **Markdown Rendering:** `marked.js` securely parses rich AI responses on the frontend.

## 🌟 Recent Improvements
* **Performance:** Replaced blocking network calls for stock metadata with cached `fast_info` metrics, drastically reducing loading times.
* **Security:** Secured crisis news parsing against XSS vulnerabilities.
* **UI/UX:** Overhauled sidebar for full mobile responsiveness and corrected rendering issues with dynamic currency indicators.
* **Reliability:** Eliminated overlapping concurrent fetch requests and improved backend exception handling.

## 💻 Installation & Setup

1. **Clone the repository:**
   ```bash
   git clone https://github.com/bensamurai90/stocksense.git
   cd stocksense
   ```

2. **Create a Virtual Environment:**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows use: .\venv\Scripts\activate
   ```

3. **Install Dependencies:**
   ```bash
   pip install -r requirements.txt
   ```

4. **Run the Application:**
   ```bash
   uvicorn main:app --host 0.0.0.0 --port 8501 --reload
   ```

5. **Access the Dashboard:**
   Open your browser and navigate to `http://127.0.0.1:8501`

## ⚠️ Disclaimer
**Not Investment Advice.** This tool is for educational and demonstration purposes only. The AI summaries and stock data should not be used as the sole basis for making financial decisions.
