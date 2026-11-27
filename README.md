# Bybit Crypto Price Tracker (Telegram Bot + Mini App)

A lightweight cryptocurrency price tracker and alert bot built with **Python 3.11+**, **aiogram 3.x**, **FastAPI**, **aiosqlite**, and **aiohttp**, powered by the **Bybit Public API v5** (no private API keys required).

## Project Structure

- `main.py` — Unified `asyncio` entrypoint running FastAPI (`uvicorn` on port `8000`), `aiogram` polling, and the background alert/Solana worker concurrently.
- `bot.py` — Telegram bot commands (`/start` with Mini App button, `/price` for tracked coins).
- `api.py` — FastAPI backend serving REST endpoints (`/api/watchlist/...`, `/api/search`, `/api/alerts/...`, `/api/kline/...`, `/api/solana/...`) and static files from `webapp/`.
- `worker.py` — Background worker checking Bybit price alerts every 5 seconds and new DexScreener Solana listings every 20 seconds.
- `database.py` — Async SQLite storage (`tracker.db`) for users, watchlists (`SOLUSDT` added by default), price alerts, seen Solana tokens, and Solana alert settings.
- `bybit_client.py` — Async Bybit v5 REST client (`/v5/market/tickers` and `/v5/market/kline`).
- `solana_client.py` — Async DexScreener REST client for new Solana token profiles and pair enrichment.
- `webapp/` — Telegram Mini App frontend (`index.html`, `style.css`, `app.js`) with Bybit Watchlist, interactive TradingView Lightweight Charts candlestick view, and Solana Listings tab.

## Setup

1. Create and activate a virtual environment:

   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .venv\Scripts\Activate.ps1
   # Linux/macOS:
   source .venv/bin/activate
   ```

2. Install dependencies:

   ```bash
   pip install -r requirements.txt
   ```

3. Configure environment variables:

   ```bash
   cp .env.example .env
   ```

   Edit `.env` and set your Telegram bot token from `@BotFather`:

   ```env
   BOT_TOKEN=123456789:your_bot_token
   WEBAPP_URL=https://your-tunnel-url.trycloudflare.com
   ```

## Exposing Port 8000 for Telegram Mini App (`WEBAPP_URL`)

Telegram requires an **HTTPS** URL for Mini App buttons. During local development, expose port `8000` with `cloudflared` or `ngrok`:

### Option A: Cloudflare Tunnel (`cloudflared`)

```bash
cloudflared tunnel --url http://localhost:8000
```

Copy the generated `https://...trycloudflare.com` URL into `WEBAPP_URL` inside `.env`.

### Option B: ngrok

```bash
ngrok http 8000
```

Copy the generated `https://...ngrok-free.app` URL into `WEBAPP_URL` inside `.env`.

## Running the App

Start the FastAPI server, Telegram bot, and background alert worker together:

```bash
python main.py
```

- **Mini App / API:** `http://localhost:8000` (uses fallback test user ID `123456789` when opened in a regular desktop browser)
- **Bot commands:** `/start`, `/price`
- Press `Ctrl+C` to gracefully shut down all services.
