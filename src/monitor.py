"""Background poller — deteksi PPPoE up/down dan kirim notifikasi ke Telegram."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot

from .config import AppConfig, ServerConfig
from .config_store import ConfigStore
from .customers import CustomerDirectory
from .formatter import (
    fmt_daily_report,
    fmt_down_alert,
    fmt_iface_down,
    fmt_iface_up,
    fmt_internet_down,
    fmt_internet_up,
    fmt_mass_down_alert,
    fmt_mass_down_recovery,
    fmt_onu_down,
    fmt_onu_up,
    fmt_up_alert,
)
from .mikrotik import MikrotikClient
from .olt import OltClient
from .storage import ServerStorage, Storage

log = logging.getLogger(__name__)
_TZ = ZoneInfo("Asia/Jakarta")


class Monitor:
    def __init__(
        self,
        cfg: AppConfig,
        clients: list[tuple[ServerConfig, MikrotikClient, OltClient | None]],
        storage: Storage,
        bot: Bot,
        directory: CustomerDirectory,
        config_store: ConfigStore | None = None,
    ):
        self.cfg = cfg
        self.clients = clients          # (ServerConfig, MikrotikClient, OltClient|None)
        self.storage = storage
        self.bot = bot
        self.directory = directory
        self.config_store = config_store
        self._task: asyncio.Task | None = None
        self._scheduler_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    @property
    def olt(self) -> OltClient | None:
        """OLT pertama yang aktif (backward compat untuk /onu, /sinkron)."""
        for _, _, o in self.clients:
            if o:
                return o
        return None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="pppoe-monitor")
        if self.cfg.monitor.daily_report_hour >= 0:
            self._scheduler_task = asyncio.create_task(self._run_scheduler(), name="daily-report")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task
        if self._scheduler_task:
            await self._scheduler_task

    @staticmethod
    def _pause_flag_path() -> Path:
        from pathlib import Path as _Path
        return _Path(__file__).parent.parent / "data" / "bot_paused"

    @classmethod
    def is_paused(cls) -> bool:
        return cls._pause_flag_path().exists()

    @classmethod
    def set_paused(cls, paused: bool) -> None:
        p = cls._pause_flag_path()
        if paused:
            p.touch()
        elif p.exists():
            p.unlink()

    async def _run(self) -> None:
        interval = self.cfg.monitor.poll_interval_seconds
        log.info("Monitor started — %d server(s), interval=%ds", len(self.clients), interval)
        while not self._stop.is_set():
            if self.is_paused():
                log.debug("Monitor di-pause — skip poll")
            else:
                # OLT per server: ambil duluan supaya data ONU fresh saat PPPoE check
                for sc, _, olt in self.clients:
                    if olt:
                        await self._safe_tick_olt(sc.name, olt)
                async def _tick_server(sc, mt):
                    await self._safe_tick(sc, mt)
                    await self._safe_tick_health(sc, mt)

                await asyncio.gather(*[_tick_server(sc, mt) for sc, mt, _ in self.clients])
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _safe_tick(self, sc: ServerConfig, mt: MikrotikClient) -> None:
        ss = ServerStorage(self.storage, sc.name)
        try:
            await self._tick(sc, mt, ss)
        except Exception:
            log.exception("Monitor tick PPPoE gagal: %s", sc.name)

    async def _safe_tick_health(self, sc: ServerConfig, mt: MikrotikClient) -> None:
        ss = ServerStorage(self.storage, sc.name)
        try:
            await self._tick_health(sc, mt, ss)
        except Exception:
            log.exception("Monitor tick health gagal: %s", sc.name)

    def _build_onu_mac_map(self, server_name: str = "") -> dict[str, dict]:
        """Baca onu_state dari DB untuk server tertentu, return mac → ONU row dict."""
        mac_map: dict[str, dict] = {}
        prefix = f"{server_name}:" if server_name else ""
        for row in self.storage.list_onu_states():
            port_key = row.get("port", "")
            if prefix and not port_key.startswith(prefix):
                continue
            mac = row.get("mac", "").upper().replace("-", ":").strip()
            if mac:
                mac_map[mac] = row
        return mac_map

    def _has_olt(self, sc: ServerConfig) -> bool:
        for s, _, olt in self.clients:
            if s.name == sc.name and olt:
                return True
        return False

    async def _tick(self, sc: ServerConfig, mt: MikrotikClient, ss: ServerStorage) -> None:
        secrets, actives = await mt.snapshot()
        active_by_name = {a.name: a for a in actives}
        secret_by_name = {s.name: s for s in secrets}
        now = int(time.time())

        # Cache ONU MAC map dari DB untuk server ini
        onu_mac_map = self._build_onu_mac_map(sc.name) if self._has_olt(sc) else {}

        for name, secret in secret_by_name.items():
            if secret.disabled:
                continue
            active = active_by_name.get(name)
            is_online = active is not None
            prev = ss.get_state(name)
            caller_mac = active.caller_id if active else None

            if prev is None:
                ss.upsert_state(
                    name=name,
                    is_online=is_online,
                    ts=now,
                    last_address=active.address if active else None,
                    notified_state=int(is_online),
                    last_mac=caller_mac,
                )
                continue

            was_online = bool(prev["is_online"])
            last_change = int(prev["last_change_ts"])
            last_notified = prev["last_notified_state"]

            if is_online != was_online:
                ss.upsert_state(
                    name=name,
                    is_online=is_online,
                    ts=now,
                    last_address=active.address if active else prev["last_address"],
                    notified_state=None,
                    last_mac=caller_mac if caller_mac else prev.get("last_mac"),
                )
                ss.log_event(name, "up" if is_online else "down", now)
                last_change = now
                was_online = is_online
            elif is_online and caller_mac:
                # Update MAC saat masih online (tanpa reset timestamp)
                ss.upsert_state(
                    name=name,
                    is_online=is_online,
                    ts=last_change,
                    last_address=active.address,
                    notified_state=last_notified,
                    last_mac=caller_mac,
                )

            if is_online and last_notified != 1:
                if self.cfg.monitor.notify_on_up:
                    customer = self.directory.get(name)
                    # Cek apakah ONU juga recovery
                    last_mac = prev.get("last_mac") or caller_mac or ""
                    onu_info = onu_mac_map.get(last_mac.upper()) if last_mac else None
                    await self._notify(fmt_up_alert(secret, active, customer, sc.name, onu_info))
                ss.mark_notified(name, 1)
                continue

            if not is_online and last_notified != 0:
                if (now - last_change) >= self.cfg.monitor.down_grace_seconds:
                    if self.cfg.monitor.notify_on_down:
                        customer = self.directory.get(name)
                        # Lookup ONU berdasarkan MAC terakhir
                        last_mac = prev.get("last_mac") or ""
                        onu_info = onu_mac_map.get(last_mac.upper()) if last_mac else None
                        await self._notify(
                            fmt_down_alert(secret, prev["last_address"], last_change, customer, sc.name, onu_info)
                        )
                    ss.mark_notified(name, 0)

        # Alert bertingkat — cek offline massal per server
        if self.cfg.monitor.mass_down_threshold > 0:
            stats = ss.get_pppoe_stats()
            await self._check_mass_down(sc, ss, stats)

    async def _check_mass_down(self, sc: ServerConfig, ss: ServerStorage, stats: dict) -> None:
        offline_count = stats.get("offline") or 0
        total = stats.get("total") or 0
        threshold = self.cfg.monitor.mass_down_threshold
        is_normal = offline_count < threshold
        now = int(time.time())

        prev = ss.get_sys_state("mass_down")
        if prev is None:
            ss.upsert_sys_state("mass_down", is_normal, now, int(is_normal), str(offline_count))
            return

        was_normal = bool(prev["is_up"])
        last_notified = prev["last_notified_state"]

        if is_normal != was_normal:
            ss.upsert_sys_state("mass_down", is_normal, now, None, str(offline_count))

        if not is_normal and last_notified != 0:
            await self._notify(fmt_mass_down_alert(offline_count, total, sc.name, threshold))
            ss.mark_sys_notified("mass_down", 0)
        elif is_normal and last_notified != 1:
            await self._notify(fmt_mass_down_recovery(offline_count, total, sc.name))
            ss.mark_sys_notified("mass_down", 1)

    async def _tick_health(self, sc: ServerConfig, mt: MikrotikClient, ss: ServerStorage) -> None:
        if not self.cfg.health.enabled:
            return
        ifaces, defaults = await mt.snapshot_health()
        now = int(time.time())

        if self.cfg.health.notify_interface:
            allowed_types = set(self.cfg.health.interface_types)
            for iface in ifaces:
                if iface.disabled:
                    continue
                if allowed_types and iface.type not in allowed_types:
                    continue
                is_up = iface.running
                prev = ss.get_iface_state(iface.name)

                if prev is None:
                    ss.upsert_iface_state(
                        name=iface.name,
                        is_up=is_up,
                        ts=now,
                        notified_state=int(is_up),
                        ever_up=is_up,
                    )
                    continue

                was_up = bool(prev["is_up"])
                ever_up = bool(prev["ever_up"]) or is_up
                last_notified = prev["last_notified_state"]

                if is_up != was_up:
                    ss.upsert_iface_state(
                        name=iface.name,
                        is_up=is_up,
                        ts=now,
                        notified_state=None,
                        ever_up=ever_up,
                    )

                if not ever_up:
                    continue

                if is_up and last_notified != 1:
                    await self._notify(fmt_iface_up(iface.name, sc.name))
                    ss.mark_iface_notified(iface.name, 1)
                elif not is_up and last_notified != 0:
                    await self._notify(fmt_iface_down(iface.name, sc.name))
                    ss.mark_iface_notified(iface.name, 0)

        if self.cfg.health.notify_internet and defaults:
            up_routes = [d for d in defaults if d.active]
            is_up = len(up_routes) > 0
            gateway = (up_routes[0].gateway if up_routes else defaults[0].gateway) or "-"
            prev = ss.get_sys_state("internet")

            if prev is None:
                ss.upsert_sys_state("internet", is_up, now, int(is_up), gateway)
            else:
                was_up = bool(prev["is_up"])
                last_notified = prev["last_notified_state"]
                if is_up != was_up:
                    ss.upsert_sys_state("internet", is_up, now, None, gateway)
                if is_up and last_notified != 1:
                    await self._notify(fmt_internet_up(sc.name, gateway))
                    ss.mark_sys_notified("internet", 1)
                elif not is_up and last_notified != 0:
                    await self._notify(fmt_internet_down(sc.name, gateway))
                    ss.mark_sys_notified("internet", 0)

    async def _run_scheduler(self) -> None:
        hour = self.cfg.monitor.daily_report_hour
        while not self._stop.is_set():
            now_local = datetime.now(_TZ)
            next_run = now_local.replace(hour=hour, minute=0, second=0, microsecond=0)
            if next_run <= now_local:
                next_run += timedelta(days=1)
            wait_secs = (next_run - now_local).total_seconds()
            log.info("Daily report scheduled in %.0fs at %s", wait_secs, next_run.strftime("%Y-%m-%d %H:%M"))
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=wait_secs)
                break
            except asyncio.TimeoutError:
                pass
            try:
                await self.send_daily_report()
            except Exception:
                log.exception("Gagal kirim daily report")

    async def _safe_tick_olt(self, server_name: str, olt: OltClient) -> None:
        try:
            await self._tick_olt(server_name, olt)
        except Exception:
            log.exception("Monitor tick OLT gagal: %s", server_name)

    async def _tick_olt(self, server_name: str, olt: OltClient) -> None:
        grace = (self.cfg.olt.down_grace_seconds if self.cfg.olt else 120)
        onus = await olt.fetch_onu_list()
        now = int(time.time())
        instance = self.cfg.instance_name

        # MAC PPPoE yang sudah terpantau — ONU dengan MAC ini tidak perlu notif terpisah
        pppoe_macs = self.storage.get_pppoe_macs(server_name + ":")

        for onu in onus:
            is_up = onu.is_up
            port_key = f"{server_name}:{onu.port}"
            prev = self.storage.get_onu_state(port_key)

            if prev is None:
                self.storage.upsert_onu_state(
                    port=port_key, is_up=is_up, onu_name=onu.name,
                    mac=onu.mac, rx_power=onu.rx_power, ts=now, notified_state=int(is_up),
                )
                continue

            was_up = bool(prev["is_up"])
            last_change = int(prev["last_change_ts"])
            last_notified = prev["last_notified_state"]

            if is_up != was_up:
                self.storage.upsert_onu_state(
                    port=port_key, is_up=is_up, onu_name=onu.name,
                    mac=onu.mac, rx_power=onu.rx_power, ts=now, notified_state=None,
                )
                last_change = now
            else:
                self.storage.upsert_onu_state(
                    port=port_key, is_up=is_up, onu_name=onu.name,
                    mac=onu.mac, rx_power=onu.rx_power, ts=last_change, notified_state=last_notified,
                )

            # Skip notifikasi ONU jika MAC ini sudah punya PPPoE user —
            # PPPoE DOWN/UP alert sudah embed info ONU, notif ganda tidak perlu
            mac_norm = onu.mac_normalized
            if mac_norm and mac_norm in pppoe_macs:
                if is_up != was_up:
                    self.storage.mark_onu_notified(port_key, int(is_up))
                continue

            notify_up = self.cfg.olt.notify_on_up if self.cfg.olt else True
            notify_down = self.cfg.olt.notify_on_down if self.cfg.olt else True

            if is_up and last_notified != 1:
                if notify_up:
                    await self._notify(fmt_onu_up(onu.port, onu.name, onu.mac, onu.rx_power, f"{instance} [{server_name}]"))
                self.storage.mark_onu_notified(port_key, 1)
            elif not is_up and last_notified != 0:
                if (now - last_change) >= grace:
                    if notify_down:
                        await self._notify(fmt_onu_down(onu.port, onu.name, onu.mac, onu.rx_power, f"{instance} [{server_name}]"))
                    self.storage.mark_onu_notified(port_key, 0)

    async def get_mac_to_pppoe_map(self) -> dict[str, tuple[str, str]]:
        """Ambil semua PPPoE active dari semua server, return MAC → (username, server_name)."""
        mac_map: dict[str, tuple[str, str]] = {}
        for sc, mt, _ in self.clients:
            try:
                _, actives = await mt.snapshot()
                for a in actives:
                    if a.caller_id:
                        mac_norm = a.caller_id.upper().replace("-", ":").strip()
                        mac_map[mac_norm] = (a.name, sc.name)
            except Exception:
                log.exception("Gagal ambil PPPoE actives dari %s untuk MAC map", sc.name)
        return mac_map

    async def sinkron_onu(self, dry_run: bool = False) -> tuple[list[tuple[str, str, str]], list[tuple[str, str]]]:
        """Cross-reference MAC PPPoE ↔ ONU MAC.

        Saves matched mappings to pppoe_onu_map in config_store (local DB),
        and optionally attempts OLT rename (may not persist on all firmware).

        Returns (matched, no_match) dimana:
          matched = list of (port, pppoe_user, server_name)
          no_match = list of (port, mac) ONU yang tidak ada match PPPoE
        """
        if not self.olt:
            return [], []

        onus = await self.olt.fetch_onu_list()
        mac_map = await self.get_mac_to_pppoe_map()

        matched: list[tuple[str, str, str]] = []
        no_match: list[tuple[str, str]] = []

        for onu in onus:
            mac = onu.mac_normalized
            if not mac or mac in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
                continue

            entry = mac_map.get(mac)
            if entry is None:
                no_match.append((onu.port, onu.mac))
                continue

            pppoe_user, server_name = entry

            if not dry_run:
                # Simpan mapping ke DB lokal (utama — tidak tergantung OLT firmware)
                if self.config_store:
                    try:
                        self.config_store.upsert_onu_map(pppoe_user, server_name, onu.port)
                    except Exception:
                        log.exception("Gagal simpan onu_map %s→%s", pppoe_user, onu.port)

                # Coba rename di OLT juga (bonus — mungkin tidak persist di beberapa firmware)
                customer = self.directory.get(pppoe_user)
                new_name = (customer.name if customer and customer.name else pppoe_user)[:32]
                try:
                    await self.olt.rename_onu(onu.pon_port, onu.onu_index, new_name)
                except Exception:
                    pass  # ignore — local mapping sudah disimpan

            matched.append((onu.port, pppoe_user, server_name))

        return matched, no_match

    async def send_daily_report(self) -> None:
        now = int(time.time())
        report_date = datetime.now(_TZ).strftime("%d %B %Y")
        for sc, _, olt in self.clients:
            ss = ServerStorage(self.storage, sc.name)
            stats = ss.get_pppoe_stats()
            down_events = ss.count_events_since(now - 86400, "down")
            top_users = ss.top_down_users(now - 86400)
            onu_stats = self.storage.get_onu_stats() if olt else None
            await self._notify(fmt_daily_report(sc.name, stats, down_events, top_users, report_date, onu_stats))

    async def _notify(self, text: str) -> None:
        try:
            await self.bot.send_message(
                chat_id=self.cfg.telegram.group_chat_id,
                text=text,
                parse_mode="HTML",
            )
        except Exception:
            log.exception("Gagal kirim notifikasi ke grup")
