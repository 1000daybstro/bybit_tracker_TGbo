from __future__ import annotations

import asyncio
import contextlib
import html
import logging
import os
from dataclasses import dataclass

from aiogram import Bot, Dispatcher, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BufferedInputFile,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    WebAppInfo,
)
from dotenv import load_dotenv

from ai_analyst import AIAnalystError, analyze_symbol, format_analysis_caption
from bybit_client import BybitAPIError, BybitClient, TickerInfo
from database import Database

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

router = Router()


@dataclass(frozen=True, slots=True)
class BotConfig:
    bot_token: str
    webapp_url: str
    gemini_api_key: str = ""


def load_config() -> BotConfig:
    """Load and validate bot environment variables."""
    load_dotenv()
    bot_token = os.getenv("BOT_TOKEN", "").strip()
    webapp_url = os.getenv("WEBAPP_URL", "").strip()
    gemini_api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not bot_token:
        raise RuntimeError("BOT_TOKEN is not set. Add it to your .env file.")
    return BotConfig(
        bot_token=bot_token,
        webapp_url=webapp_url,
        gemini_api_key=gemini_api_key,
    )


def format_price(price: float) -> str:
    """Format token prices cleanly across different magnitudes."""
    if price >= 1000:
        return f"${price:,.2f}"
    if price >= 1:
        return f"${price:,.4f}".rstrip("0").rstrip(".")
    return f"${price:.6f}".rstrip("0").rstrip(".")


def format_ticker_line(symbol: str, ticker: TickerInfo | None) -> str:
    """Format a single watchlist row for Telegram HTML output."""
    if ticker is None:
        return f"• <b>{symbol}</b>: unavailable"

    sign = "+" if ticker.price_change_24h_pct >= 0 else ""
    trend = "📈" if ticker.price_change_24h_pct >= 0 else "📉"
    return (
        f"• <b>{ticker.symbol}</b>: <code>{format_price(ticker.last_price)}</code> "
        f"({trend} {sign}{ticker.price_change_24h_pct:.2f}% 24h)"
    )


def build_start_keyboard(webapp_url: str) -> InlineKeyboardMarkup | None:
    """Build the inline keyboard with the WebApp launch button when configured."""
    if not webapp_url.startswith(("https://", "http://")):
        return None
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="🚀 Open Crypto Tracker",
                    web_app=WebAppInfo(url=webapp_url),
                )
            ]
        ]
    )


@router.message(CommandStart())
async def handle_start(message: Message, db: Database, config: BotConfig) -> None:
    """Register the user, ensure default SOLUSDT watchlist, and show WebApp button."""
    if message.from_user is None:
        return

    is_new = await db.add_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )
    watchlist = await db.get_watchlist(message.from_user.id)
    coins_text = ", ".join(f"<code>{coin}</code>" for coin in watchlist) or "none"

    greeting_note = (
        "Added <code>SOLUSDT</code> to your watchlist by default.\n"
        if is_new
        else ""
    )
    keyboard = build_start_keyboard(config.webapp_url)
    webapp_note = (
        "Use the button below to open the WebApp, or run /price to check live Bybit prices."
        if keyboard is not None
        else "Run /price to check live Bybit prices. (Set a valid <code>WEBAPP_URL</code> in <code>.env</code> to enable the WebApp button.)"
    )

    await message.answer(
        f"<b>Bybit Crypto Price Tracker</b>\n\n"
        f"{greeting_note}"
        f"Your watchlist: {coins_text}\n\n"
        f"{webapp_note}",
        reply_markup=keyboard,
    )


@router.message(Command("price"))
async def handle_price(
    message: Message,
    db: Database,
    bybit: BybitClient,
) -> None:
    """Fetch and display current Bybit spot prices for the user's watchlist."""
    if message.from_user is None:
        return

    await db.add_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )
    watchlist = await db.get_watchlist(message.from_user.id)
    if not watchlist:
        await message.answer("Your watchlist is currently empty.")
        return

    try:
        tickers = await bybit.get_prices(watchlist)
    except BybitAPIError as exc:
        logger.warning("Failed to fetch prices from Bybit: %s", exc)
        await message.answer("Could not fetch prices from Bybit right now. Please try again shortly.")
        return

    lines = [format_ticker_line(symbol, tickers.get(symbol)) for symbol in watchlist]
    await message.answer(
        "<b>Tracked Prices (Bybit Spot)</b>\n\n" + "\n".join(lines)
    )


def _normalize_analyze_symbol(raw_args: str | None) -> str:
    """Parse /analyze symbol argument, defaulting to SOLUSDT and appending USDT if omitted."""
    if not raw_args or not raw_args.strip():
        return "SOLUSDT"
    token = raw_args.strip().split()[0].lstrip("$").upper()
    if not token:
        return "SOLUSDT"
    if not token.endswith(("USDT", "USDC", "BTC", "ETH", "EUR")):
        return f"{token}USDT"
    return token


@router.message(Command("analyze"))
async def handle_analyze(
    message: Message,
    command: CommandObject,
    db: Database,
    bybit: BybitClient,
    config: BotConfig,
) -> None:
    """Generate a technical chart with EMA/Fibonacci and AI trade analysis via Gemini."""
    if message.from_user is None:
        return

    await db.add_user(
        user_id=message.from_user.id,
        username=message.from_user.username,
        first_name=message.from_user.first_name,
    )

    symbol = _normalize_analyze_symbol(command.args)
    status_msg = await message.answer(
        f"⏳ Analyzing <b>{html.escape(symbol)}</b> (1H + 4H charts &amp; Gemini AI)..."
    )

    try:
        result = await analyze_symbol(
            symbol=symbol,
            bybit=bybit,
            gemini_api_key=config.gemini_api_key,
        )
    except AIAnalystError as exc:
        logger.warning("AI analysis failed for %s: %s", symbol, exc)
        await status_msg.edit_text(f"⚠️ {html.escape(str(exc))}")
        return
    except Exception as exc:  # noqa: BLE001
        logger.exception("Unexpected error during /analyze for %s: %s", symbol, exc)
        await status_msg.edit_text("⚠️ Failed to complete analysis. Please try again later.")
        return

    photo = BufferedInputFile(
        result.chart_png,
        filename=f"{result.symbol}_analysis.png",
    )
    caption = format_analysis_caption(result, format_price)
    await message.answer_photo(photo=photo, caption=caption)
    with contextlib.suppress(Exception):
        await status_msg.delete()


async def main() -> None:
    config = load_config()
    db = Database()
    await db.init_db()

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)

    async with BybitClient() as bybit:
        logger.info("Starting Telegram bot polling...")
        await dp.start_polling(bot, db=db, bybit=bybit, config=config)


if __name__ == "__main__":
    asyncio.run(main())
