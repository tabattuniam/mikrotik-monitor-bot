"""Entry point — start bot + monitor.

Usage:
    python -m src.main /path/to/config.yaml
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from aiogram import Bot
from aiogram.client.default import DefaultBotProperties

from .bot import build_dispatcher, run_bot
from .config import load_config
from .customers import CustomerDirectory
from .mikrotik import MikrotikClient
from .monitor import Monitor
from .storage import Storage


def setup_logging(level: str, file: str | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if file:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(file, maxBytes=5 * 1024 * 1024, backupCount=3)
        )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )


async def main_async(config_path: str) -> None:
    cfg = load_config(config_path)
    setup_logging(cfg.logging.level, cfg.logging.file)
    log = logging.getLogger("main")
    log.info("Starting instance: %s", cfg.instance_name)

    clients = [(sc, MikrotikClient(sc)) for sc in cfg.servers]
    log.info("Loaded %d server(s): %s", len(clients), [sc.name for sc in cfg.servers])
    storage = Storage(cfg.storage.db_path)
    bot = Bot(token=cfg.telegram.bot_token, default=DefaultBotProperties(parse_mode="HTML"))
    directory = CustomerDirectory(
        source_url=cfg.customers.source_url,
        refresh_seconds=cfg.customers.refresh_seconds,
    )
    if cfg.customers.enabled and cfg.customers.source_url:
        await directory.start_auto_refresh()
    else:
        log.info("Customer directory disabled — bot tetap jalan tanpa data pelanggan")
    monitor = Monitor(cfg, clients, storage, bot, directory)
    dp = build_dispatcher(cfg, clients, directory, storage, monitor)

    await monitor.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop_event.set)

    bot_task = asyncio.create_task(run_bot(bot, dp), name="telegram-bot")
    stop_task = asyncio.create_task(stop_event.wait(), name="stop-wait")

    done, pending = await asyncio.wait(
        {bot_task, stop_task}, return_when=asyncio.FIRST_COMPLETED
    )
    log.info("Shutting down...")
    await monitor.stop()
    await directory.stop()
    await dp.stop_polling()
    for t in pending:
        t.cancel()
    await bot.session.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Mikrotik PPPoE Monitor Bot")
    parser.add_argument("config", help="Path ke config YAML")
    args = parser.parse_args()
    try:
        asyncio.run(main_async(args.config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
