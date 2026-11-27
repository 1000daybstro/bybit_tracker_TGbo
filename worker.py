from __future__ import annotations

import asyncio
import html
import logging
import time
from typing import Any

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo

from bybit_client import BybitAPIError, BybitClient, TickerInfo
from database import Database
from solana_client import DexScreenerAPIError, SolanaClient, SolanaTokenListing

logger = logging.getLogger(__name__)

ALERT_POLL_INTERVAL_SECONDS = 5.0
SOLANA_POLL_INTERVAL_SECONDS = 20.0


def _is_alert_triggered(alert: dict[str, Any], current_price: float) -> bool:
    target_price = float(alert["target_price"])
    direction = str(alert["direction"]).lower()
    if direction == "above":
        return current_price >= target_price
    if direction == "below":
        return current_price <= target_price
    return False


def _format_alert_message(
    alert: dict[str, Any],
    ticker: TickerInfo,
    format_price_fn: Any,
) -> str:
    direction = str(alert["direction"]).lower()
    arrow = "📈" if direction == "above" else "📉"
    condition_label = "crossed above" if direction == "above" else "dropped below"
    sign = "+" if ticker.price_change_24h_pct >= 0 else ""

    return (
        f"{arrow} <b>Price Alert Triggered!</b>\n\n"
        f"<b>{ticker.symbol}</b> {condition_label} "
        f"<code>{format_price_fn(float(alert['target_price']))}</code>\n"
        f"Current price: <code>{format_price_fn(ticker.last_price)}</code> "
        f"({sign}{ticker.price_change_24h_pct:.2f}% 24h)"
    )


def _format_compact_usd(value: float | None) -> str:
    if value is None:
        return "N/A"
    if value >= 1_000_000:
        return f"${value / 1_000_000:,.2f}M"
    if value >= 1_000:
        return f"${value / 1_000:,.1f}K"
    return f"${value:,.0f}"


def _format_pair_age(pair_created_at_ms: int | None) -> str:
    if not pair_created_at_ms:
        return "unknown"
    age_seconds = max(0, int(time.time() - pair_created_at_ms / 1000))
    if age_seconds < 60:
        return f"{age_seconds}s ago"
    if age_seconds < 3600:
        return f"{age_seconds // 60}m ago"
    if age_seconds < 86400:
        return f"{age_seconds // 3600}h ago"
    return f"{age_seconds // 86400}d ago"


def _build_solana_keyboard(dex_url: str, webapp_url: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = [
        [InlineKeyboardButton(text="🔍 View on DexScreener", url=dex_url)]
    ]
    if webapp_url.startswith(("https://", "http://")):
        rows.append(
            [
                InlineKeyboardButton(
                    text="🚀 Open Crypto Tracker",
                    web_app=WebAppInfo(url=webapp_url),
                )
            ]
        )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def _format_solana_listing_message(listing: SolanaTokenListing) -> str:
    symbol = html.escape(listing.symbol)
    name = html.escape(listing.name)
    address = html.escape(listing.token_address)
    dex_label = html.escape((listing.dex_id or "Solana DEX").upper())

    return (
        f"🆕 <b>New Solana Listing: ${symbol}</b>\n"
        f"<i>{name}</i> ({dex_label})\n\n"
        f"📋 <b>CA (tap to copy):</b>\n"
        f"<code>{address}</code>\n\n"
        f"💧 Liquidity: <b>{_format_compact_usd(listing.liquidity_usd)}</b>\n"
        f"📊 1h Volume: <b>{_format_compact_usd(listing.volume_1h)}</b>\n"
        f"🏷 FDV: <b>{_format_compact_usd(listing.fdv)}</b>\n"
        f"⏱ Pair Age: <b>{_format_pair_age(listing.pair_created_at)}</b>"
    )


async def check_alerts_once(
    db: Database,
    bybit: BybitClient,
    bot: Bot,
    webapp_url: str = "",
) -> int:
    """Evaluate all active price alerts once and send Telegram notifications for matches."""
    from bot import build_start_keyboard, format_price

    active_alerts = await db.get_alerts(active_only=True)
    if not active_alerts:
        return 0

    symbols = sorted({str(alert["symbol"]) for alert in active_alerts})
    try:
        tickers = await bybit.get_prices(symbols)
    except BybitAPIError as exc:
        logger.warning("Alert worker failed to fetch Bybit prices: %s", exc)
        return 0

    keyboard = build_start_keyboard(webapp_url)
    triggered_count = 0

    for alert in active_alerts:
        symbol = str(alert["symbol"])
        ticker = tickers.get(symbol)
        if ticker is None or not _is_alert_triggered(alert, ticker.last_price):
            continue

        deactivated = await db.deactivate_alert(int(alert["id"]))
        if not deactivated:
            continue

        triggered_count += 1
        text = _format_alert_message(alert, ticker, format_price)
        try:
            await bot.send_message(
                chat_id=int(alert["user_id"]),
                text=text,
                reply_markup=keyboard,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to send alert %s to user %s: %s",
                alert["id"],
                alert["user_id"],
                exc,
            )

    return triggered_count


async def check_solana_listings_once(
    db: Database,
    solana: SolanaClient,
    bot: Bot,
    webapp_url: str = "",
) -> int:
    """Check DexScreener for newly seen Solana tokens and notify eligible subscribers."""
    try:
        listings = await solana.get_latest_solana_listings(limit=25)
    except DexScreenerAPIError as exc:
        logger.warning("Solana listing check failed: %s", exc)
        return 0

    if not listings:
        return 0

    subscribers = await db.get_solana_subscribers()
    notifications_sent = 0

    for listing in listings:
        is_new = await db.record_solana_listing_if_new(
            token_address=listing.token_address,
            symbol=listing.symbol,
            name=listing.name,
            dex_url=listing.dex_url,
            price_usd=listing.price_usd,
            liquidity_usd=listing.liquidity_usd,
            volume_1h=listing.volume_1h,
            fdv=listing.fdv,
            pair_created_at=listing.pair_created_at,
            dex_id=listing.dex_id,
        )
        if not is_new or not subscribers:
            continue

        liquidity = listing.liquidity_usd or 0.0
        text = _format_solana_listing_message(listing)
        keyboard = _build_solana_keyboard(listing.dex_url, webapp_url)

        for sub in subscribers:
            if liquidity < sub["min_liquidity_usd"]:
                continue
            try:
                await bot.send_message(
                    chat_id=sub["user_id"],
                    text=text,
                    reply_markup=keyboard,
                    disable_web_page_preview=True,
                )
                notifications_sent += 1
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to send Solana listing %s to user %s: %s",
                    listing.token_address,
                    sub["user_id"],
                    exc,
                )

    return notifications_sent


async def run_alert_worker(
    db: Database,
    bybit: BybitClient,
    bot: Bot,
    solana: SolanaClient | None = None,
    webapp_url: str = "",
    interval_seconds: float = ALERT_POLL_INTERVAL_SECONDS,
    solana_interval_seconds: float = SOLANA_POLL_INTERVAL_SECONDS,
    stop_event: asyncio.Event | None = None,
) -> None:
    """Poll Bybit prices (5s) and Solana listings (20s) and dispatch Telegram alerts."""
    owns_solana = solana is None
    solana_client = solana or SolanaClient()
    last_solana_check = 0.0

    logger.info(
        "Background worker started (price_interval=%.1fs, solana_interval=%.1fs).",
        interval_seconds,
        solana_interval_seconds,
    )

    try:
        while stop_event is None or not stop_event.is_set():
            try:
                await check_alerts_once(
                    db=db,
                    bybit=bybit,
                    bot=bot,
                    webapp_url=webapp_url,
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unexpected error in price alert check: %s", exc)

            now = time.monotonic()
            if now - last_solana_check >= solana_interval_seconds:
                last_solana_check = now
                try:
                    await check_solana_listings_once(
                        db=db,
                        solana=solana_client,
                        bot=bot,
                        webapp_url=webapp_url,
                    )
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Unexpected error in Solana listing check: %s", exc)

            if stop_event is None:
                await asyncio.sleep(interval_seconds)
            else:
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
                except asyncio.TimeoutError:
                    continue
    finally:
        if owns_solana:
            await solana_client.close()
        logger.info("Background worker stopped.")
