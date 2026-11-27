from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

import aiohttp

logger = logging.getLogger(__name__)

DEXSCREENER_BASE_URL = "https://api.dexscreener.com"
TOKEN_PROFILES_ENDPOINT = "/token-profiles/latest/v1"
TOKENS_PAIRS_ENDPOINT = "/latest/dex/tokens"


class DexScreenerAPIError(Exception):
    """Raised when the DexScreener public API returns an error or invalid payload."""


@dataclass(frozen=True, slots=True)
class SolanaTokenListing:
    """Normalized Solana token listing enriched with DexScreener pair metrics."""

    token_address: str
    symbol: str
    name: str
    dex_url: str
    price_usd: float | None = None
    liquidity_usd: float | None = None
    volume_1h: float | None = None
    fdv: float | None = None
    pair_created_at: int | None = None
    dex_id: str | None = None
    icon_url: str | None = None


def _to_float(value: Any) -> float | None:
    if value in (None, ""):
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


class SolanaClient:
    """Async client for DexScreener public API (no API keys required)."""

    def __init__(
        self,
        base_url: str = DEXSCREENER_BASE_URL,
        timeout_seconds: float = 12.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._timeout = aiohttp.ClientTimeout(total=timeout_seconds)
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> SolanaClient:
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

    async def _get_json(self, path: str) -> Any:
        session = await self._ensure_session()
        url = f"{self.base_url}{path}"
        try:
            async with session.get(url) as response:
                response.raise_for_status()
                return await response.json()
        except aiohttp.ClientError as exc:
            raise DexScreenerAPIError(f"DexScreener request failed: {exc}") from exc
        except ValueError as exc:
            raise DexScreenerAPIError("Invalid JSON response from DexScreener.") from exc

    async def get_latest_solana_profiles(self, limit: int = 30) -> list[dict[str, Any]]:
        """Fetch latest token profiles filtered by chainId == 'solana'."""
        payload = await self._get_json(TOKEN_PROFILES_ENDPOINT)
        if not isinstance(payload, list):
            return []

        profiles: list[dict[str, Any]] = []
        seen_addresses: set[str] = set()
        for item in payload:
            if not isinstance(item, dict):
                continue
            if str(item.get("chainId", "")).lower() != "solana":
                continue
            address = str(item.get("tokenAddress", "")).strip()
            if not address or address in seen_addresses:
                continue
            seen_addresses.add(address)
            profiles.append(item)
            if len(profiles) >= limit:
                break
        return profiles

    async def get_pairs_for_tokens(
        self,
        token_addresses: list[str],
    ) -> dict[str, dict[str, Any]]:
        """Fetch the highest-liquidity Solana DEX pair for each token address."""
        best_pairs: dict[str, dict[str, Any]] = {}
        # DexScreener supports up to 30 comma-separated token addresses per request.
        for start in range(0, len(token_addresses), 30):
            batch = [addr.strip() for addr in token_addresses[start : start + 30] if addr.strip()]
            if not batch:
                continue
            joined = ",".join(batch)
            try:
                payload = await self._get_json(f"{TOKENS_PAIRS_ENDPOINT}/{joined}")
            except DexScreenerAPIError as exc:
                logger.warning("Failed to enrich Solana token batch: %s", exc)
                continue

            pairs = payload.get("pairs") if isinstance(payload, dict) else None
            if not isinstance(pairs, list):
                continue

            for pair in pairs:
                if not isinstance(pair, dict):
                    continue
                if str(pair.get("chainId", "")).lower() != "solana":
                    continue
                base_token = pair.get("baseToken") or {}
                address = str(base_token.get("address", "")).strip()
                if not address:
                    continue

                liq = _to_float((pair.get("liquidity") or {}).get("usd")) or 0.0
                existing = best_pairs.get(address)
                existing_liq = (
                    _to_float((existing.get("liquidity") or {}).get("usd")) or 0.0
                    if existing
                    else -1.0
                )
                if liq > existing_liq:
                    best_pairs[address] = pair

        return best_pairs

    async def get_latest_solana_listings(self, limit: int = 25) -> list[SolanaTokenListing]:
        """Fetch latest Solana token profiles enriched with live DEX liquidity, volume, FDV, and age."""
        profiles = await self.get_latest_solana_profiles(limit=limit)
        if not profiles:
            return []

        addresses = [str(p["tokenAddress"]).strip() for p in profiles]
        pairs_by_address = await self.get_pairs_for_tokens(addresses)

        listings: list[SolanaTokenListing] = []
        for profile in profiles:
            address = str(profile["tokenAddress"]).strip()
            pair = pairs_by_address.get(address)
            base_token = (pair or {}).get("baseToken") or {}
            liquidity = (pair or {}).get("liquidity") or {}
            volume = (pair or {}).get("volume") or {}

            symbol = str(base_token.get("symbol") or "").strip() or f"{address[:4]}..{address[-4:]}"
            name = str(base_token.get("name") or profile.get("description") or symbol).strip()
            if len(name) > 48:
                name = name[:45].rstrip() + "..."

            dex_url = str(
                (pair or {}).get("url")
                or profile.get("url")
                or f"https://dexscreener.com/solana/{address}"
            )

            listings.append(
                SolanaTokenListing(
                    token_address=address,
                    symbol=symbol,
                    name=name,
                    dex_url=dex_url,
                    price_usd=_to_float((pair or {}).get("priceUsd")),
                    liquidity_usd=_to_float(liquidity.get("usd")),
                    volume_1h=_to_float(volume.get("h1")),
                    fdv=_to_float((pair or {}).get("fdv") or (pair or {}).get("marketCap")),
                    pair_created_at=_to_int((pair or {}).get("pairCreatedAt")),
                    dex_id=str((pair or {}).get("dexId")) if (pair or {}).get("dexId") else None,
                    icon_url=str(profile.get("icon")) if profile.get("icon") else None,
                )
            )

        return listings
