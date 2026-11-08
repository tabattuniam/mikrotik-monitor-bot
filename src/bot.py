"""Telegram bot — command handler untuk /cek, /info, /online, /offline, /cari, /laporan, /help."""
from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from .config import AppConfig, ServerConfig
from .customers import CustomerDirectory, EDITABLE_FIELDS, resolve_field
from .formatter import (
    fmt_list,
    fmt_offline_list,
    fmt_onu_list_chunks,
    fmt_onu_summary,
    fmt_search_results,
    fmt_sinkron_result,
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
    "• <code>/ping &lt;ip&gt;</code> — ping IP dari Mikrotik\n"
    "• <code>/onu</code> — daftar ONU/ONT dari OLT\n"
    "• <code>/sinkron</code> — sinkron nama ONU dari data PPPoE\n"
    "• <code>/laporan</code> — laporan harian sekarang\n"
    "• <code>/refresh</code> — paksa update data pelanggan dari sumber CSV\n"
    "• <code>/editpelanggan &lt;username&gt; &lt;field&gt; &lt;nilai&gt;</code> — edit data pelanggan lokal\n"
    "• <code>/resetpelanggan &lt;username&gt; [field]</code> — hapus override lokal\n"
    "• <code>/help</code> — pesan ini\n"
    "\nField yang bisa diedit: <code>name/nama, phone/telepon, odp, area, paket, status, alamat, desa, kecamatan, kota, jatuh_tempo</code>\n"
)


def build_dispatcher(
    cfg: AppConfig,
    clients: list[tuple[ServerConfig, MikrotikClient, object]],
    directory: CustomerDirectory,
    storage: Storage,
    monitor,
    store=None,
) -> Dispatcher:
    dp = Dispatcher()
    allowed_chat = cfg.telegram.group_chat_id

    def is_allowed(msg: Message) -> bool:
        return msg.chat.id == allowed_chat

    async def find_user_all(query: str):
        """Cari pelanggan di semua server. Returns (secret, active, customer, server_name)."""
        for sc, mt, _ in clients:
            secret, active = await mt.find_user(query)
            if secret is not None:
                customer = directory.get(secret.name)
                return secret, active, customer, sc.name

        # Tidak ketemu di Mikrotik — coba directory pelanggan
        results = directory.search(query, limit=2)
        if len(results) == 1:
            c = results[0]
            for sc, mt, _ in clients:
                secret, active = await mt.find_user(c.username)
                if secret is not None:
                    return secret, active, c, sc.name

    def get_onu_for_user(pppoe_name: str, server_name: str, caller_mac: str | None) -> dict | None:
        """Cari ONU state dari DB.

        Urutan prioritas:
        1. Manual mapping (pppoe_onu_map) — paling andal, tidak tergantung MAC/mode ONU
        2. MAC match dari PPPoE active/last_mac — works jika ONU bridge mode
        3. ONU name match username — works setelah /sinkron
        """
        # 1. Cek manual mapping dulu
        if store:
            mapping = store.get_onu_map_by_pppoe(pppoe_name)
            if mapping:
                onu_port = mapping["onu_port"]
                map_server = mapping.get("server_name", "")
                # onu_state menyimpan port dengan prefix server: "SERVER:epon0/1:8"
                full_port = f"{map_server}:{onu_port}" if map_server else onu_port
                for row in storage.list_onu_states():
                    p = row.get("port", "")
                    if p == full_port or p == onu_port:
                        return row
                # Port ada di mapping tapi belum ada di onu_state (OLT belum dipoll)
                # Kembalikan dummy agar UI tahu ada mapping tapi state belum diketahui
                return {"port": onu_port, "is_up": None, "onu_name": "", "mac": "", "rx_power": "--"}

        # 2. MAC match
        from .storage import ServerStorage
        ss = ServerStorage(storage, server_name)
        state = ss.get_state(pppoe_name)
        mac = caller_mac or (state.get("last_mac") if state else None)
        if mac:
            mac_norm = mac.upper().replace("-", ":").strip()
            prefix = f"{server_name}:" if server_name else ""
            for row in storage.list_onu_states():
                if prefix and not row.get("port", "").startswith(prefix):
                    continue
                row_mac = row.get("mac", "").upper().replace("-", ":").strip()
                if row_mac == mac_norm:
                    return row

        # 3. ONU name match (setelah /sinkron, onu_name == pppoe username)
        prefix = f"{server_name}:" if server_name else ""
        for row in storage.list_onu_states():
            if prefix and not row.get("port", "").startswith(prefix):
                continue
            onu_name = row.get("onu_name", "").strip().lower()
            if onu_name and onu_name == pppoe_name.lower():
                return row

        return None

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
        onu_info = get_onu_for_user(secret.name, server_name or "", active.caller_id if active else None)
        prefix = f"📡 <b>{server_name}</b>\n" if server_name else ""
        await msg.answer(prefix + fmt_user_status(secret, active, customer, onu_info), parse_mode="HTML")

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
        onu_info = get_onu_for_user(secret.name, server_name or "", active.caller_id if active else None)
        prefix = f"📡 <b>{server_name}</b>\n" if server_name else ""
        await msg.answer(prefix + fmt_user_info(secret, active, customer, onu_info), parse_mode="HTML")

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
        for sc, mt, _ in clients:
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
        for sc, mt, _ in clients:
            try:
                secrets, actives = await mt.snapshot()
                active_names = {a.name for a in actives}
                offline_secrets = [s for s in secrets if s.name not in active_names]
                text = f"📡 <b>{sc.name}</b>\n" + fmt_offline_list(offline_secrets, directory)
                await msg.answer(text, parse_mode="HTML")
            except Exception:
                log.exception("Gagal query %s", sc.name)
                await msg.answer(f"⚠️ <b>{sc.name}</b>: Gagal koneksi ke Mikrotik.", parse_mode="HTML")

    @dp.message(Command("ping"))
    async def cmd_ping(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        ip = (command.args or "").strip()
        if not ip:
            await msg.answer(
                "Gunakan: <code>/ping &lt;ip&gt;</code>\nContoh: <code>/ping 192.168.1.1</code>",
                parse_mode="HTML",
            )
            return
        await msg.answer(f"🔄 Ping ke <code>{ip}</code>...", parse_mode="HTML")
        sc, mt, _ = clients[0]
        try:
            results = await mt.ping(ip)
            if not results:
                await msg.answer(f"❌ Tidak ada respon dari <code>{ip}</code>", parse_mode="HTML")
                return
            sent = len(results)
            received = sum(1 for r in results if r.get("status") == "reply")
            lines = [f"📡 <b>Ping</b> <code>{ip}</code> via <b>{sc.name}</b>", ""]
            for r in results:
                if r.get("status") == "reply":
                    lines.append(f"✅ Reply: <code>{r.get('time', '-')}</code>")
                else:
                    lines.append("❌ Timeout")
            lines.append(f"\nSent: {sent} | Received: {received} | Loss: {sent - received}")
            await msg.answer("\n".join(lines), parse_mode="HTML")
        except Exception as e:
            log.exception("Gagal ping %s", ip)
            await msg.answer(f"⚠️ Gagal ping: {e}")

    @dp.message(Command("laporan"))
    async def cmd_laporan(msg: Message):
        if not is_allowed(msg):
            return
        try:
            await monitor.send_daily_report()
        except Exception:
            log.exception("Gagal kirim laporan")
            await msg.answer("⚠️ Gagal mengambil data laporan.")

    @dp.message(Command("onu"))
    async def cmd_onu(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        if not monitor.olt:
            await msg.answer("⚠️ OLT tidak dikonfigurasi.")
            return
        show_all = "all" in (command.args or "").lower()
        await msg.answer("🔄 Mengambil data ONU dari OLT...")
        try:
            onus = await monitor.olt.fetch_onu_list()
            mac_map = await monitor.get_mac_to_pppoe_map()
            if show_all:
                for chunk in fmt_onu_list_chunks(onus, mac_map):
                    await msg.answer(chunk, parse_mode="HTML")
            else:
                await msg.answer(fmt_onu_summary(onus, mac_map), parse_mode="HTML")
        except Exception:
            log.exception("Gagal ambil data ONU")
            await msg.answer("⚠️ Gagal koneksi ke OLT. Cek log.")

    @dp.message(Command("sinkron"))
    async def cmd_sinkron(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        if not monitor.olt:
            await msg.answer("⚠️ OLT tidak dikonfigurasi.")
            return
        dry_run = "--preview" in (command.args or "")
        label = " (preview)" if dry_run else ""
        await msg.answer(f"🔄 Sinkronisasi ONU ↔ PPPoE (MAC matching){label}...")
        try:
            matched, no_match = await monitor.sinkron_onu(dry_run=dry_run)
            await msg.answer(fmt_sinkron_result(matched, no_match), parse_mode="HTML")
        except Exception:
            log.exception("Gagal sinkron ONU")
            await msg.answer("⚠️ Gagal sinkronisasi. Cek log.")

    @dp.message(Command("refresh"))
    async def cmd_refresh(msg: Message):
        if not is_allowed(msg):
            return
        if not cfg.customers.enabled or not cfg.customers.source_url:
            await msg.answer("⚠️ Customer directory tidak aktif (source_url tidak dikonfigurasi).")
            return
        await msg.answer("🔄 Mengambil data pelanggan dari sumber CSV...")
        try:
            count = await directory.refresh_once()
            await msg.answer(f"✅ Data pelanggan diperbarui: <b>{count}</b> entri dimuat.", parse_mode="HTML")
        except Exception as e:
            log.exception("Gagal refresh customer directory")
            await msg.answer(f"⚠️ Gagal mengambil data: {e}")

    @dp.message(Command("editpelanggan"))
    async def cmd_editpelanggan(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        args = (command.args or "").strip().split(None, 2)
        if len(args) < 3:
            await msg.answer(
                "Gunakan: <code>/editpelanggan &lt;username&gt; &lt;field&gt; &lt;nilai&gt;</code>\n"
                "Contoh: <code>/editpelanggan budi.santoso telepon 08123456789</code>\n\n"
                f"Field tersedia: <code>{', '.join(sorted(EDITABLE_FIELDS))}</code>",
                parse_mode="HTML",
            )
            return
        username, raw_field, value = args[0], args[1], args[2]
        field = resolve_field(raw_field)
        if field is None:
            await msg.answer(
                f"⚠️ Field <code>{raw_field}</code> tidak valid.\n"
                f"Field tersedia: <code>{', '.join(sorted(EDITABLE_FIELDS))}</code>",
                parse_mode="HTML",
            )
            return
        # Cek apakah username ada di directory
        customer = directory.get(username)
        if customer is None:
            await msg.answer(
                f"⚠️ Username <code>{username}</code> tidak ditemukan di data pelanggan.\n"
                "Pastikan username benar atau gunakan /cari untuk mencari.",
                parse_mode="HTML",
            )
            return
        # Simpan ke SQLite dan update memory
        storage.upsert_customer_override(username, field, value)
        directory.set_override(username, field, value)
        await msg.answer(
            f"✅ Data pelanggan <b>{customer.name}</b> (<code>{username}</code>) diperbarui:\n"
            f"<code>{field}</code> → <code>{value}</code>\n\n"
            "⚠️ Ini adalah override lokal — tidak mengubah data di sumber CSV.",
            parse_mode="HTML",
        )

    @dp.message(Command("resetpelanggan"))
    async def cmd_resetpelanggan(msg: Message, command: CommandObject):
        if not is_allowed(msg):
            return
        args = (command.args or "").strip().split(None, 1)
        if not args or not args[0]:
            await msg.answer(
                "Gunakan:\n"
                "• <code>/resetpelanggan &lt;username&gt; &lt;field&gt;</code> — hapus 1 field\n"
                "• <code>/resetpelanggan &lt;username&gt;</code> — hapus semua override",
                parse_mode="HTML",
            )
            return
        username = args[0]
        if len(args) == 2:
            raw_field = args[1]
            field = resolve_field(raw_field)
            if field is None:
                await msg.answer(f"⚠️ Field <code>{raw_field}</code> tidak valid.", parse_mode="HTML")
                return
            deleted = storage.delete_customer_override(username, field)
            directory.del_override(username, field)
            if deleted:
                await msg.answer(
                    f"✅ Override <code>{field}</code> untuk <code>{username}</code> dihapus.",
                    parse_mode="HTML",
                )
            else:
                await msg.answer(
                    f"ℹ️ Tidak ada override <code>{field}</code> untuk <code>{username}</code>.",
                    parse_mode="HTML",
                )
        else:
            # Hapus semua override untuk username ini
            all_ov = storage.list_customer_overrides(username)
            if not all_ov:
                await msg.answer(
                    f"ℹ️ Tidak ada override untuk <code>{username}</code>.",
                    parse_mode="HTML",
                )
                return
            for row in all_ov:
                storage.delete_customer_override(username, row["field"])
                directory.del_override(username, row["field"])
            fields_removed = ", ".join(r["field"] for r in all_ov)
            await msg.answer(
                f"✅ Semua override untuk <code>{username}</code> dihapus: <code>{fields_removed}</code>",
                parse_mode="HTML",
            )

    return dp


async def run_bot(bot: Bot, dp: Dispatcher) -> None:
    await dp.start_polling(bot, handle_signals=False)
