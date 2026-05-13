"""Telegram bot — command handler untuk /cek, /info, /online, /offline, /cari, /laporan, /help."""
from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .config import AppConfig, ServerConfig
from .customers import CustomerDirectory
from .formatter import (
    fmt_list,
    fmt_offline_list,
    fmt_search_results,
    fmt_user_info,
    fmt_user_status,
)
from .mikrotik import MikrotikClient
from .storage import Storage

log = logging.getLogger(__name__)


HELP_TEXT = (
    "<b>Mikrotik Monitor Bot</b>\n\n"
    "Command:\n"
    "• <code>/cek &lt;nama&gt;</code> — cek status koneksi PPPoE\n"
    "• <code>/info &lt;nama&gt;</code> — detail lengkap pelanggan\n"
    "• <code>/online</code> — daftar PPPoE yang sedang online\n"
    "• <code>/offline</code> — daftar PPPoE yang sedang offline\n"
    "• <code>/cari &lt;kata&gt;</code> — cari pelanggan by nama/username\n"
    "• <code>/laporan</code> — laporan harian sekarang\n"
    "• <code>/help</code> — pesan ini\n"
)


def build_dispatcher(
    cfg: AppConfig,
    clients: list[tuple[ServerConfig, MikrotikClient]],
    directory: CustomerDirectory,
    storage: Storage,
    monitor,
) -> Dispatcher:
    dp = Dispatcher()
    allowed_chat = cfg.telegram.group_chat_id

    def is_allowed(msg: Message) -> bool:
        return msg.chat.id == allowed_chat

    async def find_user_all(query: str):
        """Cari pelanggan di semua server. Returns (secret, active, customer, server_name)."""
        for sc, mt in clients:
            secret, active = await mt.find_user(query)
            if secret is not None:
                customer = directory.get(secret.name)
                return secret, active, customer, sc.name

        # Tidak ketemu di Mikrotik — coba directory pelanggan
        results = directory.search(query, limit=2)
        if len(results) == 1:
            c = results[0]
            for sc, mt in clients:
                secret, active = await mt.find_user(c.username)
                if secret is not None:
                    return secret, active, c, sc.name

        return None, None, None, None

    @dp.message(Command("start", "help"))
    async def cmd_help(msg: Message):
        if not is_allowed(msg):
            return
        await msg.answer(HELP_TEXT, parse_mode="HTML")

    @dp.message(Command("cek"))
    async def cmd_cek(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        query = (command.args or "").strip()
        if not query:
            await msg.answer(
                "Gunakan: <code>/cek &lt;nama&gt;</code>\nContoh: <code>/cek anis</code>",
                parse_mode="HTML",
            )
            return
        try:
            secret, active, customer, server_name = await find_user_all(query)
        except Exception:
            log.exception("Gagal query Mikrotik")
            await msg.answer("⚠️ Gagal koneksi ke Mikrotik. Cek log.")
            return

        if secret is None:
            await msg.answer(
                f"❓ Tidak ditemukan pelanggan dengan kata kunci: <code>{query}</code>",
                parse_mode="HTML",
            )
            return
        prefix = f"📡 <b>{server_name}</b>\n" if server_name else ""
        await msg.answer(prefix + fmt_user_status(secret, active, customer), parse_mode="HTML")

    @dp.message(Command("info"))
    async def cmd_info(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        query = (command.args or "").strip()
        if not query:
            await msg.answer("Gunakan: <code>/info &lt;nama&gt;</code>", parse_mode="HTML")
            return
        try:
            secret, active, customer, server_name = await find_user_all(query)
        except Exception:
            log.exception("Gagal query Mikrotik")
            await msg.answer("⚠️ Gagal koneksi ke Mikrotik.")
            return

        if secret is None:
            await msg.answer(f"❓ Tidak ditemukan: <code>{query}</code>", parse_mode="HTML")
            return
        prefix = f"📡 <b>{server_name}</b>\n" if server_name else ""
        await msg.answer(prefix + fmt_user_info(secret, active, customer), parse_mode="HTML")

    @dp.message(Command("cari"))
    async def cmd_cari(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        query = (command.args or "").strip()
        if not query or len(query) < 2:
            await msg.answer("Gunakan: <code>/cari &lt;min 2 karakter&gt;</code>", parse_mode="HTML")
            return
        results = directory.search(query)
        await msg.answer(fmt_search_results(results), parse_mode="HTML")

    @dp.message(Command("online"))
    async def cmd_online(msg: Message):
        if not is_allowed(msg):
            return
        for sc, mt in clients:
            try:
                secrets, actives = await mt.snapshot()
                active_names = {a.name for a in actives}
                offline_count = sum(1 for s in secrets if not s.disabled and s.name not in active_names)
                text = f"📡 <b>{sc.name}</b>\n" + fmt_list(actives, offline_count)
                await msg.answer(text, parse_mode="HTML")
            except Exception:
                log.exception("Gagal query %s", sc.name)
                await msg.answer(f"⚠️ <b>{sc.name}</b>: Gagal koneksi ke Mikrotik.", parse_mode="HTML")

    @dp.message(Command("offline"))
    async def cmd_offline(msg: Message):
        if not is_allowed(msg):
            return
        for sc, mt in clients:
            try:
                secrets, actives = await mt.snapshot()
                active_names = {a.name for a in actives}
                offline_secrets = [s for s in secrets if s.name not in active_names]
                text = f"📡 <b>{sc.name}</b>\n" + fmt_offline_list(offline_secrets, directory)
                await msg.answer(text, parse_mode="HTML")
            except Exception:
                log.exception("Gagal query %s", sc.name)
                await msg.answer(f"⚠️ <b>{sc.name}</b>: Gagal koneksi ke Mikrotik.", parse_mode="HTML")

    @dp.message(Command("laporan"))
    async def cmd_laporan(msg: Message):
        if not is_allowed(msg):
            return
        try:
            await monitor.send_daily_report()
        except Exception:
            log.exception("Gagal kirim laporan")
            await msg.answer("⚠️ Gagal mengambil data laporan.")

    return dp


async def run_bot(bot: Bot, dp: Dispatcher) -> None:
    await dp.start_polling(bot, handle_signals=False)
