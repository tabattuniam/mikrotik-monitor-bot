"""Telegram bot — command handler untuk /cek, /info, /online, /offline, /cari, /help."""
from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .config import AppConfig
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


def build_dispatcher(cfg: AppConfig, mt: MikrotikClient, directory: CustomerDirectory, storage: Storage, monitor) -> Dispatcher:
    dp = Dispatcher()
    allowed_chat = cfg.telegram.group_chat_id

    def is_allowed(msg: Message) -> bool:
        return msg.chat.id == allowed_chat

    async def find_user(query: str):
        """Resolve query → (secret, active, customer). Cek di Mikrotik & directory pelanggan."""
        # 1) Cari di Mikrotik (exact match nama PPP atau substring di nama/comment)
        secret, active = await mt.find_user(query)
        if secret is not None:
            customer = directory.get(secret.name)
            return secret, active, customer

        # 2) Tidak ketemu di Mikrotik — cek di directory pelanggan
        # Mungkin user pakai nama pelanggan (bukan username PPP)
        results = directory.search(query, limit=2)
        if len(results) == 1:
            # Match unik di directory — coba resolve ke PPP secret-nya
            c = results[0]
            secret, active = await mt.find_user(c.username)
            return secret, active, c

        return None, None, None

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
                "Gunakan: <code>/cek &lt;nama&gt;</code>\n"
                "Contoh: <code>/cek anis</code>",
                parse_mode="HTML",
            )
            return
        try:
            secret, active, customer = await find_user(query)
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
        await msg.answer(fmt_user_status(secret, active, customer), parse_mode="HTML")

    @dp.message(Command("info"))
    async def cmd_info(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        query = (command.args or "").strip()
        if not query:
            await msg.answer(
                "Gunakan: <code>/info &lt;nama&gt;</code>",
                parse_mode="HTML",
            )
            return
        try:
            secret, active, customer = await find_user(query)
        except Exception:
            log.exception("Gagal query Mikrotik")
            await msg.answer("⚠️ Gagal koneksi ke Mikrotik.")
            return

        if secret is None:
            await msg.answer(
                f"❓ Tidak ditemukan: <code>{query}</code>",
                parse_mode="HTML",
            )
            return
        await msg.answer(fmt_user_info(secret, active, customer), parse_mode="HTML")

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
        try:
            secrets, actives = await mt.snapshot()
        except Exception:
            log.exception("Gagal query Mikrotik")
            await msg.answer("⚠️ Gagal koneksi ke Mikrotik.")
            return
        active_names = {a.name for a in actives}
        offline_count = sum(1 for s in secrets if not s.disabled and s.name not in active_names)
        await msg.answer(fmt_list(actives, offline_count), parse_mode="HTML")

    @dp.message(Command("offline"))
    async def cmd_offline(msg: Message):
        if not is_allowed(msg):
            return
        try:
            secrets, actives = await mt.snapshot()
        except Exception:
            log.exception("Gagal query Mikrotik")
            await msg.answer("⚠️ Gagal koneksi ke Mikrotik.")
            return
        active_names = {a.name for a in actives}
        offline_secrets = [s for s in secrets if s.name not in active_names]
        await msg.answer(fmt_offline_list(offline_secrets, directory), parse_mode="HTML")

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
