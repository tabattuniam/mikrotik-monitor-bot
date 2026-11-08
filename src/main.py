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
from .config import load_config, ServerConfig
from .config_store import ConfigStore
from .customers import CustomerDirectory
from .mikrotik import MikrotikClient
from .monitor import Monitor
from .olt import OltClient, create_olt_client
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

    storage = Storage(cfg.storage.db_path)
    bot = Bot(token=cfg.telegram.bot_token, default=DefaultBotProperties(parse_mode="HTML"))

    # Baca server + OLT dari config DB (web UI)
    config_db_path = str(Path(cfg.storage.db_path).parent / "config.db")
    store = ConfigStore(config_db_path)
    store.seed_from_yaml(cfg)  # isi dari YAML jika DB masih kosong

    db_servers = [s for s in store.list_servers() if s["enabled"]]
    clients: list[tuple[ServerConfig, MikrotikClient, OltClient | None]] = []
    for sv in db_servers:
        sc = ServerConfig(
            name=sv["name"], host=sv["host"], port=sv["port"],
            username=sv["username"], password=sv["password"],
            use_tls=bool(sv["use_tls"]), timeout=sv["timeout"],
        )
        # OLT pertama yang aktif untuk server ini
        olt_rows = [o for o in store.list_olts(sv["id"]) if o["enabled"]]
        olt = None
        if olt_rows:
            o = olt_rows[0]
            olt = create_olt_client(
                host=o["host"], port=o["port"],
                username=o["username"], password=o["password"],
                timeout=o["timeout"], olt_type=o.get("olt_type", "hioso"),
            )
            log.info("OLT aktif: %s → %s:%d [%s]", sv["name"], o["host"], o["port"], o.get("olt_type","hioso"))
        clients.append((sc, MikrotikClient(sc), olt))

    log.info("Loaded %d server(s): %s", len(clients), [sc.name for sc, _, _ in clients])

    directory = CustomerDirectory(
        source_url=cfg.customers.source_url,
        refresh_seconds=cfg.customers.refresh_seconds,
    )
    if cfg.customers.enabled and cfg.customers.source_url:
        await directory.start_auto_refresh()
    else:
        log.info("Customer directory disabled — bot tetap jalan tanpa data pelanggan")
    # Load local overrides dari SQLite ke memory directory
    directory.load_overrides(storage.list_customer_overrides())

    monitor = Monitor(cfg, clients, storage, bot, directory, config_store=store)
    dp = build_dispatcher(cfg, clients, directory, storage, monitor, store)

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
