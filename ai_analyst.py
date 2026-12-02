from __future__ import annotations

import asyncio
import html
import io
import logging
import os
from dataclasses import dataclass
from typing import Literal

import matplotlib

# Use a non-interactive backend before importing pyplot/mplfinance.
matplotlib.use("Agg")

import matplotlib.pyplot as plt
import mplfinance as mpf
import pandas as pd
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

from bybit_client import BybitAPIError, BybitClient, Candle

logger = logging.getLogger(__name__)

GEMINI_MODEL = "gemini-2.5-flash"
FIB_RATIOS: tuple[float, ...] = (0.236, 0.382, 0.500, 0.618, 0.786)
FIB_COLORS: tuple[str, ...] = ("#38bdf8", "#818cf8", "#facc15", "#fb923c", "#f472b6")


class AIAnalystError(Exception):
    """Raised when market analysis or chart generation cannot be completed."""


class TradeAnalysis(BaseModel):
    """Structured trade recommendation returned by Gemini."""

    trend_4h: str = Field(..., description="Краткая оценка тренда на 4H таймфрейме на русском")
    trend_1h: str = Field(..., description="Краткая оценка тренда на 1H таймфрейме на русском")
    action: Literal["LONG", "SHORT", "WAIT"]
    confidence: int = Field(..., ge=1, le=10)
    entry_price: float = Field(..., gt=0)
    stop_loss: float = Field(..., gt=0)
    take_profit: float = Field(..., gt=0)
    risk_reward: str = Field(..., description="Соотношение риск/прибыль, например '1:2.5'")
    summary: str = Field(..., description="Краткий технический вывод и обоснование на русском")


@dataclass(frozen=True, slots=True)
class FibonacciLevels:
    """Fibonacci retracement levels computed from the active swing range."""

    swing_high: float
    swing_low: float
    direction: Literal["bullish", "bearish"]
    levels: dict[str, float]


@dataclass(frozen=True, slots=True)
class AnalysisResult:
    """Complete output of an AI market analysis run."""

    symbol: str
    category: str
    current_price: float
    fib_levels: FibonacciLevels
    analysis: TradeAnalysis
    chart_png: bytes


def candles_to_dataframe(candles: list[Candle]) -> pd.DataFrame:
    """Convert OHLCV Candle dataclasses into an mplfinance-compatible DataFrame."""
    if not candles:
        raise ValueError("Cannot build DataFrame from empty candle list.")

    df = pd.DataFrame(
        {
            "Open": [c.open for c in candles],
            "High": [c.high for c in candles],
            "Low": [c.low for c in candles],
            "Close": [c.close for c in candles],
            "Volume": [c.volume for c in candles],
        },
        index=pd.to_datetime([c.time for c in candles], unit="s", utc=True),
    )
    df.index.name = "Date"
    return df


def calculate_fibonacci_levels(df: pd.DataFrame) -> FibonacciLevels:
    """Calculate Fibonacci retracement levels from the swing high and swing low."""
    high_idx = df["High"].idxmax()
    low_idx = df["Low"].idxmin()
    swing_high = float(df.loc[high_idx, "High"])
    swing_low = float(df.loc[low_idx, "Low"])
    price_range = max(swing_high - swing_low, 1e-12)

    direction: Literal["bullish", "bearish"] = (
        "bullish" if high_idx >= low_idx else "bearish"
    )

    levels: dict[str, float] = {}
    for ratio in FIB_RATIOS:
        label = f"{ratio:.3f}"
        if direction == "bullish":
            levels[label] = swing_high - price_range * ratio
        else:
            levels[label] = swing_low + price_range * ratio

    return FibonacciLevels(
        swing_high=swing_high,
        swing_low=swing_low,
        direction=direction,
        levels=levels,
    )


def render_analysis_chart(
    symbol: str,
    df_1h: pd.DataFrame,
    fib: FibonacciLevels,
) -> bytes:
    """Render a dark-themed 1h candlestick chart with EMA(20, 50) and Fib lines to PNG bytes."""
    ema20 = df_1h["Close"].ewm(span=20, adjust=False).mean()
    ema50 = df_1h["Close"].ewm(span=50, adjust=False).mean()

    market_colors = mpf.make_marketcolors(
        up="#16c784",
        down="#ea3943",
        edge="inherit",
        wick="inherit",
        volume={"up": "#16c784", "down": "#ea3943"},
    )
    style = mpf.make_mpf_style(
        base_mpf_style="nightclouds",
        marketcolors=market_colors,
        facecolor="#0f1419",
        figcolor="#0f1419",
        edgecolor="#334155",
        gridcolor="#1e293b",
        gridstyle="--",
        rc={
            "axes.labelcolor": "#cbd5e1",
            "xtick.color": "#94a3b8",
            "ytick.color": "#94a3b8",
        },
    )

    addplots = [
        mpf.make_addplot(ema20, color="#38bdf8", width=1.3, label="EMA 20"),
        mpf.make_addplot(ema50, color="#f59e0b", width=1.3, label="EMA 50"),
    ]

    fib_items = list(fib.levels.items())
    hlines = dict(
        hlines=[price for _, price in fib_items],
        colors=list(FIB_COLORS[: len(fib_items)]),
        linestyle="--",
        linewidths=0.9,
        alpha=0.85,
    )

    fig, axes = mpf.plot(
        df_1h,
        type="candle",
        style=style,
        volume=True,
        addplot=addplots,
        hlines=hlines,
        ylabel="Price (USDT)",
        ylabel_lower="Volume",
        figsize=(11, 6.5),
        tight_layout=True,
        returnfig=True,
    )

    try:
        price_ax = axes[0]
        price_ax.set_title(
            f"{symbol} · 1H · EMA(20/50) & Fibonacci",
            color="#f8fafc",
            fontsize=12,
            fontweight="bold",
            pad=10,
        )
        x_pos = len(df_1h) - 1
        for (label, price), color in zip(fib_items, FIB_COLORS, strict=False):
            price_ax.text(
                x_pos,
                price,
                f" Fib {label} ({price:.4g})",
                color=color,
                fontsize=8,
                va="bottom",
                ha="right",
                bbox={"facecolor": "#0f1419", "alpha": 0.7, "edgecolor": "none", "pad": 1.2},
            )
        price_ax.legend(
            loc="upper left",
            facecolor="#18212b",
            edgecolor="#334155",
            labelcolor="#e2e8f0",
            fontsize=8,
        )

        buf = io.BytesIO()
        fig.savefig(
            buf,
            format="png",
            dpi=150,
            bbox_inches="tight",
            facecolor=fig.get_facecolor(),
        )
        buf.seek(0)
        return buf.getvalue()
    finally:
        plt.close(fig)


def _summarize_timeframe(name: str, df: pd.DataFrame) -> str:
    ema20 = float(df["Close"].ewm(span=20, adjust=False).mean().iloc[-1])
    ema50 = float(df["Close"].ewm(span=50, adjust=False).mean().iloc[-1])
    last_close = float(df["Close"].iloc[-1])
    period_high = float(df["High"].max())
    period_low = float(df["Low"].min())
    change_pct = (
        ((last_close - float(df["Open"].iloc[0])) / float(df["Open"].iloc[0])) * 100.0
        if float(df["Open"].iloc[0]) > 0
        else 0.0
    )
    avg_vol = float(df["Volume"].mean())
    last_vol = float(df["Volume"].iloc[-1])

    recent_bars = [
        f"{idx.strftime('%m-%d %H:%M')}: O={row.Open:.6g} H={row.High:.6g} "
        f"L={row.Low:.6g} C={row.Close:.6g} V={row.Volume:.2f}"
        for idx, row in df.tail(8).iterrows()
    ]
    bars_text = "\n".join(recent_bars)

    return (
        f"=== {name} ({len(df)} candles) ===\n"
        f"Last Close: {last_close:.6g} | Period Change: {change_pct:+.2f}%\n"
        f"High: {period_high:.6g} | Low: {period_low:.6g}\n"
        f"EMA20: {ema20:.6g} | EMA50: {ema50:.6g}\n"
        f"Last Volume: {last_vol:.2f} (Avg: {avg_vol:.2f})\n"
        f"Recent 8 bars:\n{bars_text}"
    )


def _build_gemini_prompt(
    symbol: str,
    category: str,
    df_1h: pd.DataFrame,
    df_4h: pd.DataFrame,
    fib: FibonacciLevels,
) -> str:
    fib_lines = "\n".join(
        f"- Fib {label}: {price:.6g}" for label, price in fib.levels.items()
    )
    return (
        f"You are a strict, risk-averse institutional swing/intraday crypto technical analyst (1H + 4H).\n"
        f"Analyze the attached 1H candlestick chart (with EMA 20 in cyan, EMA 50 in orange, "
        f"and Fibonacci retracement levels) alongside the 1H and 4H OHLCV metrics for {symbol} ({category}).\n\n"
        f"{_summarize_timeframe('4H Timeframe', df_4h)}\n\n"
        f"{_summarize_timeframe('1H Timeframe', df_1h)}\n\n"
        f"=== Fibonacci Retracement ({fib.direction} swing: low={fib.swing_low:.6g}, high={fib.swing_high:.6g}) ===\n"
        f"{fib_lines}\n\n"
        f"Strict Trading Rules (MANDATORY):\n"
        f"1. Trend Alignment: Evaluate the 4H macro structure first, then 1H pullbacks around EMA(20, 50) and Fibonacci levels.\n"
        f"2. NO Counter-Trend Trades: Counter-trend setups against the 4H trend are strictly FORBIDDEN. "
        f"Only propose LONG in a 4H bullish structure or SHORT in a 4H bearish structure.\n"
        f"3. Minimum Risk/Reward >= 1:2.0: Potential profit (|take_profit - entry_price|) MUST be at least 2.0x "
        f"the stop-loss distance (|entry_price - stop_loss|).\n"
        f"4. Capital Preservation: If the market is in tight sideways chop, lacks clear 1H/4H alignment, "
        f"or cannot achieve Risk/Reward >= 2.0 cleanly at key technical levels, you MUST output action = 'WAIT' "
        f"and confidence <= 5.\n"
        f"5. Output Language: Write trend_4h, trend_1h, and summary in concise, clear Russian."
    )


def calculate_rr_ratio(analysis: TradeAnalysis) -> float:
    """Calculate absolute Risk/Reward ratio: |TP - entry| / |entry - SL|."""
    risk = abs(analysis.entry_price - analysis.stop_loss)
    if risk <= 0:
        return 0.0
    reward = abs(analysis.take_profit - analysis.entry_price)
    return reward / risk


def _call_gemini_sync(
    api_key: str,
    prompt: str,
    chart_png: bytes,
) -> TradeAnalysis:
    client = genai.Client(api_key=api_key)
    response = client.models.generate_content(
        model=GEMINI_MODEL,
        contents=[
            types.Part.from_bytes(data=chart_png, mime_type="image/png"),
            prompt,
        ],
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=TradeAnalysis,
            temperature=0.2,
        ),
    )

    if isinstance(response.parsed, TradeAnalysis):
        return response.parsed
    if response.text:
        return TradeAnalysis.model_validate_json(response.text)
    raise AIAnalystError("Gemini returned an empty response.")


async def _fetch_kline_pair(
    bybit: BybitClient,
    symbol: str,
) -> tuple[str, list[Candle], list[Candle]]:
    """Fetch 1h (100) and 4h (60) candles, falling back to spot if linear is unavailable."""
    for category in ("linear", "spot"):
        candles_1h, candles_4h = await asyncio.gather(
            bybit.get_kline(symbol=symbol, interval="60", category=category, limit=100),
            bybit.get_kline(symbol=symbol, interval="240", category=category, limit=60),
        )
        if candles_1h and candles_4h:
            return category, candles_1h, candles_4h

    raise AIAnalystError(
        f"No 1h/4h OHLCV data found on Bybit for symbol '{symbol}'."
    )


async def analyze_symbol(
    symbol: str,
    bybit: BybitClient,
    gemini_api_key: str | None = None,
) -> AnalysisResult:
    """Fetch 1h/4h data, render chart with EMA & Fibonacci, and run Gemini analysis."""
    api_key = (gemini_api_key or os.getenv("GEMINI_API_KEY", "")).strip()
    if not api_key:
        raise AIAnalystError("GEMINI_API_KEY is not configured in the environment.")

    normalized_symbol = symbol.strip().upper()
    if not normalized_symbol:
        raise AIAnalystError("Ticker symbol must not be empty.")

    try:
        category, candles_1h, candles_4h = await _fetch_kline_pair(bybit, normalized_symbol)
    except BybitAPIError as exc:
        raise AIAnalystError(f"Bybit data error for {normalized_symbol}: {exc}") from exc

    df_1h = candles_to_dataframe(candles_1h)
    df_4h = candles_to_dataframe(candles_4h)
    fib = calculate_fibonacci_levels(df_1h)
    current_price = float(df_1h["Close"].iloc[-1])

    chart_png = await asyncio.to_thread(
        render_analysis_chart,
        normalized_symbol,
        df_1h,
        fib,
    )
    prompt = _build_gemini_prompt(
        symbol=normalized_symbol,
        category=category,
        df_1h=df_1h,
        df_4h=df_4h,
        fib=fib,
    )

    try:
        analysis = await asyncio.to_thread(_call_gemini_sync, api_key, prompt, chart_png)
    except AIAnalystError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.exception("Gemini analysis failed for %s", normalized_symbol)
        raise AIAnalystError(f"Gemini API error: {exc}") from exc

    return AnalysisResult(
        symbol=normalized_symbol,
        category=category,
        current_price=current_price,
        fib_levels=fib,
        analysis=analysis,
        chart_png=chart_png,
    )


def format_analysis_caption(
    result: AnalysisResult,
    format_price_fn: object,
    is_auto: bool = False,
) -> str:
    """Format TradeAnalysis into a Telegram HTML caption within the 1024-char photo limit."""
    a = result.analysis
    action_emoji = {"LONG": "🟢", "SHORT": "🔴", "WAIT": "🟡"}.get(a.action, "⚪️")

    price_fmt = format_price_fn if callable(format_price_fn) else (lambda p: f"${p:,.4f}")
    auto_badge = "🔔 <b>AUTO AI SIGNAL</b>\n" if is_auto else ""
    header = (
        f"{auto_badge}"
        f"🤖 <b>AI Market Analyst · {html.escape(result.symbol)}</b> ({result.category})\n"
        f"💵 Цена: <code>{price_fmt(result.current_price)}</code>\n\n"
        f"{action_emoji} <b>Сигнал: {a.action}</b> (уверенность: <b>{a.confidence}/10</b>)\n"
        f"• 4H: {html.escape(a.trend_4h)}\n"
        f"• 1H: {html.escape(a.trend_1h)}\n\n"
        f"🎯 <b>Торговые уровни:</b>\n"
        f"• Вход: <code>{price_fmt(a.entry_price)}</code>\n"
        f"• Stop-Loss: <code>{price_fmt(a.stop_loss)}</code>\n"
        f"• Take-Profit: <code>{price_fmt(a.take_profit)}</code>\n"
        f"• R/R: <code>{html.escape(a.risk_reward)}</code>\n\n"
    )

    summary_prefix = "📝 <b>Вывод:</b> "
    max_caption = 1024
    remaining = max_caption - len(header) - len(summary_prefix)
    if remaining <= 0:
        return header[:max_caption]

    raw_summary = a.summary.strip()
    summary_text = html.escape(raw_summary)
    if len(summary_text) > remaining:
        trimmed = raw_summary
        while trimmed and len(html.escape(trimmed + "...")) > remaining:
            trimmed = trimmed[:-1]
        summary_text = html.escape(trimmed.rstrip() + "...")
    return f"{header}{summary_prefix}{summary_text}"
