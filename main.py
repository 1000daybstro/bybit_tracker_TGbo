from __future__ import annotations

import asyncio
import contextlib
import logging
import os

import uvicorn
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode

from api import create_app
from bot import load_config, router
from bybit_client import BybitClient
from database import Database
from solana_client import SolanaClient
from worker import run_alert_worker

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)


def _get_server_bind() -> tuple[str, int]:
    host = os.getenv("WEBAPP_HOST", "0.0.0.0").strip() or "0.0.0.0"
    port_raw = os.getenv("WEBAPP_PORT", "8000").strip() or "8000"
    try:
        port = int(port_raw)
    except ValueError as exc:
        raise RuntimeError(f"Invalid WEBAPP_PORT value: {port_raw!r}") from exc
    return host, port


async def main() -> None:
    """Initialize SQLite storage and run FastAPI, aiogram polling, and alert worker."""
    config = load_config()
    host, port = _get_server_bind()

    db = Database()
    await db.init_db()

    bot = Bot(
        token=config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher()
    dp.include_router(router)

    stop_event = asyncio.Event()

    async with BybitClient() as bybit, SolanaClient() as solana:
        app = create_app(db=db, bybit=bybit, solana=solana)
        uvicorn_config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="info",
        )
        server = uvicorn.Server(uvicorn_config)
        # Keep signal handling unified under asyncio.run() so Ctrl+C stops all tasks cleanly.
        server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

        uvicorn_task = asyncio.create_task(server.serve(), name="uvicorn-api")
        polling_task = asyncio.create_task(
            dp.start_polling(
                bot,
                db=db,
                bybit=bybit,
                config=config,
                handle_signals=False,
            ),
            name="aiogram-polling",
        )
        worker_task = asyncio.create_task(
            run_alert_worker(
                db=db,
                bybit=bybit,
                bot=bot,
                solana=solana,
                webapp_url=config.webapp_url,
                stop_event=stop_event,
            ),
            name="price-alert-worker",
        )

        tasks = [uvicorn_task, polling_task, worker_task]
        logger.info("Starting API server on http://%s:%s, bot polling, and alert worker.", host, port)

        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for finished in done:
                exc = finished.exception()
                if exc is not None and not isinstance(exc, asyncio.CancelledError):
                    raise exc
        finally:
            logger.info("Shutting down services...")
            stop_event.set()
            server.should_exit = True
            with contextlib.suppress(RuntimeError):
                await dp.stop_polling()

            still_running = [task for task in tasks if not task.done()]
            if still_running:
                _, remaining = await asyncio.wait(still_running, timeout=5.0)
                for task in remaining:
                    task.cancel()
                if remaining:
                    await asyncio.gather(*remaining, return_exceptions=True)

            await asyncio.gather(*tasks, return_exceptions=True)
            await bot.session.close()
            logger.info("Shutdown complete.")


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user.")
