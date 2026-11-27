from __future__ import annotations

import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI, HTTPException, Query
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from bybit_client import (
    VALID_KLINE_INTERVALS,
    BybitAPIError,
    BybitClient,
    Candle,
    TickerInfo,
)
from database import Database
from solana_client import DexScreenerAPIError, SolanaClient, SolanaTokenListing

WEBAPP_DIR = Path(__file__).resolve().parent / "webapp"
SEARCH_CACHE_TTL_SECONDS = 15.0
POPULAR_SYMBOLS = (
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "TONUSDT",
    "SUIUSDT",
    "XRPUSDT",
    "BNBUSDT",
    "DOGEUSDT",
    "AVAXUSDT",
    "LINKUSDT",
)


class WatchlistAddRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)


class AlertCreateRequest(BaseModel):
    symbol: str = Field(..., min_length=1, max_length=32)
    target_price: float = Field(..., gt=0)
    direction: Literal["above", "below"] | None = None


class SolanaSettingsUpdateRequest(BaseModel):
    enabled: bool | None = None
    min_liquidity_usd: float | None = Field(default=None, ge=0)


class _TickerSearchCache:
    """Short-lived in-memory cache for Bybit spot ticker snapshots used in search."""

    def __init__(self, ttl_seconds: float = SEARCH_CACHE_TTL_SECONDS) -> None:
        self._ttl_seconds = ttl_seconds
        self._expires_at = 0.0
        self._tickers: list[TickerInfo] = []

    async def get_all(self, bybit: BybitClient) -> list[TickerInfo]:
        now = time.monotonic()
        if self._tickers and now < self._expires_at:
            return self._tickers

        tickers = await bybit.get_tickers(category="spot")
        self._tickers = tickers
        self._expires_at = now + self._ttl_seconds
        return tickers


class _SolanaListingsCache:
    """Short-lived cache for DexScreener Solana token listings."""

    def __init__(self, ttl_seconds: float = 15.0) -> None:
        self._ttl_seconds = ttl_seconds
        self._expires_at = 0.0
        self._listings: list[SolanaTokenListing] = []

    async def get_latest(self, solana: SolanaClient) -> list[SolanaTokenListing]:
        now = time.monotonic()
        if self._listings and now < self._expires_at:
            return self._listings

        listings = await solana.get_latest_solana_listings(limit=30)
        self._listings = listings
        self._expires_at = now + self._ttl_seconds
        return listings


def _serialize_ticker_summary(ticker: TickerInfo) -> dict[str, Any]:
    return {
        "symbol": ticker.symbol,
        "last_price": ticker.last_price,
        "price_change_24h_pct": round(ticker.price_change_24h_pct, 4),
    }


def _rank_search_matches(
    tickers: list[TickerInfo],
    query: str,
    limit: int,
) -> list[TickerInfo]:
    if not query:
        by_symbol = {t.symbol: t for t in tickers}
        popular = [by_symbol[s] for s in POPULAR_SYMBOLS if s in by_symbol]
        if len(popular) >= limit:
            return popular[:limit]
        seen = {t.symbol for t in popular}
        rest = sorted(
            (t for t in tickers if t.symbol.endswith("USDT") and t.symbol not in seen),
            key=lambda t: t.symbol,
        )
        return (popular + rest)[:limit]

    matches = [t for t in tickers if query in t.symbol]
    matches.sort(
        key=lambda t: (
            0 if t.symbol.startswith(query) else 1,
            0 if t.symbol.endswith("USDT") else 1,
            len(t.symbol),
            t.symbol,
        )
    )
    return matches[:limit]


def _serialize_candle(candle: Candle) -> dict[str, Any]:
    return {
        "time": candle.time,
        "open": candle.open,
        "high": candle.high,
        "low": candle.low,
        "close": candle.close,
        "volume": candle.volume,
    }


def _serialize_solana_listing(item: SolanaTokenListing | dict[str, Any]) -> dict[str, Any]:
    if isinstance(item, dict):
        return {
            "token_address": item["token_address"],
            "symbol": item.get("symbol") or "",
            "name": item.get("name") or "",
            "dex_url": item.get("dex_url") or "",
            "price_usd": item.get("price_usd"),
            "liquidity_usd": item.get("liquidity_usd"),
            "volume_1h": item.get("volume_1h"),
            "fdv": item.get("fdv"),
            "pair_created_at": item.get("pair_created_at"),
            "dex_id": item.get("dex_id"),
            "icon_url": item.get("icon_url"),
        }
    return {
        "token_address": item.token_address,
        "symbol": item.symbol,
        "name": item.name,
        "dex_url": item.dex_url,
        "price_usd": item.price_usd,
        "liquidity_usd": item.liquidity_usd,
        "volume_1h": item.volume_1h,
        "fdv": item.fdv,
        "pair_created_at": item.pair_created_at,
        "dex_id": item.dex_id,
        "icon_url": item.icon_url,
    }


def create_app(
    db: Database | None = None,
    bybit: BybitClient | None = None,
    solana: SolanaClient | None = None,
) -> FastAPI:
    """Create the FastAPI application serving REST endpoints and the Mini App frontend."""
    owns_bybit = bybit is None
    owns_solana = solana is None
    database = db or Database()
    bybit_client = bybit or BybitClient()
    solana_client = solana or SolanaClient()
    search_cache = _TickerSearchCache()
    solana_cache = _SolanaListingsCache()

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        await database.init_db()
        try:
            yield
        finally:
            if owns_bybit:
                await bybit_client.close()
            if owns_solana:
                await solana_client.close()

    app = FastAPI(title="Bybit Crypto Tracker Mini App", lifespan=lifespan)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/watchlist/{user_id}")
    async def get_watchlist(user_id: int) -> dict[str, Any]:
        await database.ensure_user(user_id)
        symbols = await database.get_watchlist(user_id)
        alerts = await database.get_alerts(user_id=user_id, active_only=True)

        alerts_by_symbol: dict[str, list[dict[str, Any]]] = {}
        for alert in alerts:
            alerts_by_symbol.setdefault(alert["symbol"], []).append(alert)

        tickers: dict[str, TickerInfo] = {}
        warning: str | None = None
        if symbols:
            try:
                tickers = await bybit_client.get_prices(symbols)
            except BybitAPIError as exc:
                warning = str(exc)

        items: list[dict[str, Any]] = []
        for symbol in symbols:
            ticker = tickers.get(symbol)
            items.append(
                {
                    "symbol": symbol,
                    "last_price": ticker.last_price if ticker else None,
                    "price_change_24h_pct": (
                        round(ticker.price_change_24h_pct, 4) if ticker else None
                    ),
                    "high_price_24h": ticker.high_price_24h if ticker else None,
                    "low_price_24h": ticker.low_price_24h if ticker else None,
                    "alerts": alerts_by_symbol.get(symbol, []),
                }
            )

        response: dict[str, Any] = {"user_id": user_id, "items": items}
        if warning is not None:
            response["warning"] = warning
        return response

    @app.get("/api/search")
    async def search_tickers(
        q: str = Query(default="", max_length=32),
        limit: int = Query(default=15, ge=1, le=50),
    ) -> dict[str, Any]:
        query = q.strip().upper()
        try:
            tickers = await search_cache.get_all(bybit_client)
        except BybitAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        ranked = _rank_search_matches(tickers, query=query, limit=limit)
        return {
            "query": query,
            "results": [_serialize_ticker_summary(t) for t in ranked],
        }

    @app.post("/api/watchlist/{user_id}")
    async def add_to_watchlist(
        user_id: int,
        payload: WatchlistAddRequest,
    ) -> dict[str, Any]:
        symbol = payload.symbol.strip().upper()
        if not symbol:
            raise HTTPException(status_code=400, detail="Symbol must not be empty.")

        await database.ensure_user(user_id)

        try:
            ticker = await bybit_client.get_ticker(symbol)
        except BybitAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        if ticker is None:
            raise HTTPException(
                status_code=404,
                detail=f"Ticker '{symbol}' was not found on Bybit spot.",
            )

        added = await database.add_to_watchlist(user_id, ticker.symbol)
        return {
            "user_id": user_id,
            "symbol": ticker.symbol,
            "added": added,
            "last_price": ticker.last_price,
            "price_change_24h_pct": round(ticker.price_change_24h_pct, 4),
        }

    @app.delete("/api/watchlist/{user_id}/{symbol}")
    async def remove_from_watchlist(user_id: int, symbol: str) -> dict[str, Any]:
        normalized = symbol.strip().upper()
        removed = await database.remove_from_watchlist(user_id, normalized)
        if not removed:
            raise HTTPException(
                status_code=404,
                detail=f"Ticker '{normalized}' is not in watchlist.",
            )
        return {"user_id": user_id, "symbol": normalized, "removed": True}

    @app.post("/api/alerts/{user_id}")
    async def create_alert(
        user_id: int,
        payload: AlertCreateRequest,
    ) -> dict[str, Any]:
        symbol = payload.symbol.strip().upper()
        if not symbol:
            raise HTTPException(status_code=400, detail="Symbol must not be empty.")

        await database.ensure_user(user_id)

        direction = payload.direction
        if direction is None:
            try:
                ticker = await bybit_client.get_ticker(symbol)
            except BybitAPIError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            if ticker is None:
                raise HTTPException(
                    status_code=404,
                    detail=f"Ticker '{symbol}' was not found on Bybit spot.",
                )
            direction = "above" if payload.target_price >= ticker.last_price else "below"

        try:
            alert_id = await database.create_alert(
                user_id=user_id,
                symbol=symbol,
                target_price=payload.target_price,
                direction=direction,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        return {
            "id": alert_id,
            "user_id": user_id,
            "symbol": symbol,
            "target_price": payload.target_price,
            "direction": direction,
            "is_active": 1,
        }

    @app.delete("/api/alerts/{user_id}/{alert_id}")
    async def delete_alert(user_id: int, alert_id: int) -> dict[str, Any]:
        deleted = await database.delete_alert(alert_id=alert_id, user_id=user_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Alert not found.")
        return {"deleted": True, "alert_id": alert_id}

    @app.get("/api/kline/{symbol}")
    async def get_kline(
        symbol: str,
        interval: str = Query(default="60"),
        limit: int = Query(default=100, ge=10, le=500),
        category: str = Query(default="linear"),
    ) -> dict[str, Any]:
        normalized_symbol = symbol.strip().upper()
        normalized_interval = interval.strip()
        if not normalized_symbol:
            raise HTTPException(status_code=400, detail="Symbol must not be empty.")
        if normalized_interval not in VALID_KLINE_INTERVALS:
            raise HTTPException(
                status_code=400,
                detail=f"Unsupported interval '{interval}'.",
            )

        used_category = category
        try:
            candles = await bybit_client.get_kline(
                symbol=normalized_symbol,
                interval=normalized_interval,
                category=category,
                limit=limit,
            )
            if not candles and category == "linear":
                used_category = "spot"
                candles = await bybit_client.get_kline(
                    symbol=normalized_symbol,
                    interval=normalized_interval,
                    category="spot",
                    limit=limit,
                )
        except BybitAPIError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        return {
            "symbol": normalized_symbol,
            "interval": normalized_interval,
            "category": used_category,
            "candles": [_serialize_candle(c) for c in candles],
        }

    @app.get("/api/solana/listings")
    async def get_solana_listings(
        min_liquidity: float = Query(default=0.0, ge=0),
        limit: int = Query(default=30, ge=1, le=50),
    ) -> dict[str, Any]:
        warning: str | None = None
        items: list[dict[str, Any]] = []
        try:
            listings = await solana_cache.get_latest(solana_client)
            items = [_serialize_solana_listing(item) for item in listings]
        except DexScreenerAPIError as exc:
            warning = str(exc)
            recent = await database.get_recent_solana_listings(limit=50)
            items = [_serialize_solana_listing(row) for row in recent]

        filtered = [
            item
            for item in items
            if (item.get("liquidity_usd") or 0.0) >= min_liquidity
        ][:limit]

        response: dict[str, Any] = {
            "min_liquidity": min_liquidity,
            "listings": filtered,
        }
        if warning is not None:
            response["warning"] = warning
        return response

    @app.get("/api/solana/settings/{user_id}")
    async def get_solana_settings(user_id: int) -> dict[str, Any]:
        return await database.get_solana_settings(user_id)

    @app.post("/api/solana/settings/{user_id}")
    async def update_solana_settings(
        user_id: int,
        payload: SolanaSettingsUpdateRequest,
    ) -> dict[str, Any]:
        try:
            return await database.update_solana_settings(
                user_id=user_id,
                enabled=payload.enabled,
                min_liquidity_usd=payload.min_liquidity_usd,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    WEBAPP_DIR.mkdir(parents=True, exist_ok=True)
    app.mount("/", StaticFiles(directory=WEBAPP_DIR, html=True), name="webapp")
    return app


app = create_app()
