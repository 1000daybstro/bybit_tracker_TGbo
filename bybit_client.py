from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

import aiohttp

BYBIT_BASE_URL = "https://api.bybit.com"
TICKERS_ENDPOINT = "/v5/market/tickers"
KLINE_ENDPOINT = "/v5/market/kline"
VALID_KLINE_INTERVALS = frozenset(
    {"1", "3", "5", "15", "30", "60", "120", "240", "360", "720", "D", "W", "M"}
)


class BybitAPIError(Exception):
    """Raised when the Bybit public REST API returns an error or invalid payload."""


@dataclass(frozen=True, slots=True)
class TickerInfo:
    """Normalized market ticker data from Bybit v5 /v5/market/tickers."""

    symbol: str
    last_price: float
    price_change_24h_pct: float
    high_price_24h: float | None = None
    low_price_24h: float | None = None
    volume_24h: float | None = None


@dataclass(frozen=True, slots=True)
class Candle:
    """Normalized OHLCV candlestick bar for Lightweight Charts (Unix seconds)."""

    time: int
    open: float
    high: float
    low: float
    close: float
    volume: float


def _parse_optional_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    return float(value)


class BybitClient:
    """Async client for Bybit Public API v5 market tickers (no API keys required)."""

    def __init__(
        self,
        base_url: str = BYBIT_BASE_URL,
        timeout_seconds: float = 10.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> BybitClient:
        await self._ensure_session()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _ensure_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=self._timeout)
        return self._session

    async def close(self) -> None:
        """Close the underlying HTTP session."""
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    async def get_tickers(
        self,
        category: str = "spot",
        symbol: str | None = None,
    ) -> list[TickerInfo]:
        """Fetch ticker snapshots from Bybit /v5/market/tickers.

        Bybit returns `price24hPcnt` as a decimal ratio (e.g. "0.0345" -> +3.45%),
        which is converted here to percentage points.
        """
        params: dict[str, str] = {"category": category}
        if symbol is not None:
            normalized = symbol.strip().upper()
            if not normalized:
                raise ValueError("Symbol must not be empty.")
            params["symbol"] = normalized

        session = await self._ensure_session()
        url = f"{self.base_url}{TICKERS_ENDPOINT}"

        try:
            async with session.get(url, params=params) as response:
                response.raise_for_status()
                payload = await response.json()
        except aiohttp.ClientError as exc:
            raise BybitAPIError(f"Bybit request failed: {exc}") from exc
        except ValueError as exc:
            raise BybitAPIError("Invalid JSON response from Bybit.") from exc

        if payload.get("retCode") != 0:
            ret_msg = payload.get("retMsg", "Unknown error")
            raise BybitAPIError(f"Bybit API error ({payload.get('retCode')}): {ret_msg}")

        raw_list = payload.get("result", {}).get("list", [])
        tickers: list[TickerInfo] = []
        for item in raw_list:
            last_price_raw = item.get("lastPrice")
            if last_price_raw in (None, ""):
                continue

            # Bybit v5 returns price24hPcnt as a fractional change (0.05 == 5%).
            pcnt_raw = item.get("price24hPcnt")
            change_pct = float(pcnt_raw) * 100.0 if pcnt_raw not in (None, "") else 0.0

            tickers.append(
                TickerInfo(
                    symbol=str(item["symbol"]),
                    last_price=float(last_price_raw),
                    price_change_24h_pct=change_pct,
                    high_price_24h=_parse_optional_float(item.get("highPrice24h")),
                    low_price_24h=_parse_optional_float(item.get("lowPrice24h")),
                    volume_24h=_parse_optional_float(item.get("volume24h")),
                )
            )

        return tickers

    async def get_ticker(
        self,
        symbol: str,
        category: str = "spot",
    ) -> TickerInfo | None:
        """Fetch current price and 24h change for a single symbol."""
        tickers = await self.get_tickers(category=category, symbol=symbol)
        return tickers[0] if tickers else None

    async def get_prices(
        self,
        symbols: Sequence[str],
        category: str = "spot",
    ) -> dict[str, TickerInfo]:
        """Fetch ticker info for a sequence of symbols keyed by uppercase symbol."""
        normalized = [s.strip().upper() for s in symbols if s.strip()]
        if not normalized:
            return {}

        if len(normalized) == 1:
            ticker = await self.get_ticker(normalized[0], category=category)
            return {ticker.symbol: ticker} if ticker is not None else {}

        wanted = set(normalized)
        all_tickers = await self.get_tickers(category=category)
        return {t.symbol: t for t in all_tickers if t.symbol in wanted}

    async def get_available_symbols(
        self,
        category: str = "spot",
        quote_asset: str | None = "USDT",
    ) -> list[str]:
        """Return sorted available ticker symbols from Bybit."""
        tickers = await self.get_tickers(category=category)
        suffix = quote_asset.strip().upper() if quote_asset else None
        symbols = [
            t.symbol
            for t in tickers
            if suffix is None or t.symbol.endswith(suffix)
        ]
        return sorted(symbols)

    async def get_kline(
        self,
        symbol: str,
        interval: str = "60",
        category: str = "linear",
        limit: int = 100,
    ) -> list[Candle]:
        """Fetch historical OHLCV candles from Bybit /v5/market/kline sorted ascending."""
        normalized_symbol = symbol.strip().upper()
        if not normalized_symbol:
            raise ValueError("Symbol must not be empty.")

        normalized_interval = interval.strip()
        if normalized_interval not in VALID_KLINE_INTERVALS:
            raise ValueError(f"Unsupported kline interval: {interval!r}")

        bounded_limit = max(1, min(int(limit), 1000))
        params = {
            "category": category,
            "symbol": normalized_symbol,
            "interval": normalized_interval,
            "limit": str(bounded_limit),
        }

        session = await self._ensure_session()
        url = f"{self.base_url}{KLINE_ENDPOINT}"

        try:
            async with session.get(url, params=params) as response:
                response.raise_for_status()
                payload = await response.json()
        except aiohttp.ClientError as exc:
            raise BybitAPIError(f"Bybit kline request failed: {exc}") from exc
        except ValueError as exc:
            raise BybitAPIError("Invalid JSON response from Bybit kline endpoint.") from exc

        if payload.get("retCode") != 0:
            ret_msg = payload.get("retMsg", "Unknown error")
            raise BybitAPIError(f"Bybit API error ({payload.get('retCode')}): {ret_msg}")

        raw_list = payload.get("result", {}).get("list", [])
        candles: list[Candle] = []
        for row in raw_list:
            if not isinstance(row, (list, tuple)) or len(row) < 6:
                continue
            candles.append(
                Candle(
                    time=int(row[0]) // 1000,
                    open=float(row[1]),
                    high=float(row[2]),
                    low=float(row[3]),
                    close=float(row[4]),
                    volume=float(row[5]),
                )
            )

        # Bybit returns klines newest-first; sort ascending for charting libraries.
        candles.sort(key=lambda c: c.time)
        return candles
