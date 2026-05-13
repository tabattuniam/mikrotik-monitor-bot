"""Background poller — deteksi PPPoE up/down dan kirim notifikasi ke Telegram."""
from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram import Bot

from .config import AppConfig, ServerConfig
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
    fmt_up_alert,
)
from .mikrotik import MikrotikClient
from .storage import ServerStorage, Storage

log = logging.getLogger(__name__)
_TZ = ZoneInfo("Asia/Jakarta")


class Monitor:
    def __init__(
        self,
        cfg: AppConfig,
        clients: list[tuple[ServerConfig, MikrotikClient]],
        storage: Storage,
        bot: Bot,
        directory: CustomerDirectory,
    ):
        self.cfg = cfg
        self.clients = clients
        self.storage = storage
        self.bot = bot
        self.directory = directory
        self._task: asyncio.Task | None = None
        self._scheduler_task: asyncio.Task | None = None
        self._stop = asyncio.Event()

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

    async def _run(self) -> None:
        interval = self.cfg.monitor.poll_interval_seconds
        log.info("Monitor started — %d server(s), interval=%ds", len(self.clients), interval)
        while not self._stop.is_set():
            await asyncio.gather(*[self._safe_tick(sc, mt) for sc, mt in self.clients])
            await asyncio.gather(*[self._safe_tick_health(sc, mt) for sc, mt in self.clients])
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

    async def _tick(self, sc: ServerConfig, mt: MikrotikClient, ss: ServerStorage) -> None:
        secrets, actives = await mt.snapshot()
        active_by_name = {a.name: a for a in actives}
        secret_by_name = {s.name: s for s in secrets}
        now = int(time.time())

        for name, secret in secret_by_name.items():
            if secret.disabled:
                continue
            active = active_by_name.get(name)
            is_online = active is not None
            prev = ss.get_state(name)

            if prev is None:
                ss.upsert_state(
                    name=name,
                    is_online=is_online,
                    ts=now,
                    last_address=active.address if active else None,
                    notified_state=int(is_online),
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
                )
                ss.log_event(name, "up" if is_online else "down", now)
                last_change = now
                was_online = is_online

            if is_online and last_notified != 1:
                if self.cfg.monitor.notify_on_up:
                    customer = self.directory.get(name)
                    await self._notify(fmt_up_alert(secret, active, customer, sc.name))
                ss.mark_notified(name, 1)
                continue

            if not is_online and last_notified != 0:
                if (now - last_change) >= self.cfg.monitor.down_grace_seconds:
                    if self.cfg.monitor.notify_on_down:
                        customer = self.directory.get(name)
                        await self._notify(
                            fmt_down_alert(secret, prev["last_address"], last_change, customer, sc.name)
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

    async def send_daily_report(self) -> None:
        now = int(time.time())
        report_date = datetime.now(_TZ).strftime("%d %B %Y")
        for sc, _ in self.clients:
            ss = ServerStorage(self.storage, sc.name)
            stats = ss.get_pppoe_stats()
            down_events = ss.count_events_since(now - 86400, "down")
            top_users = ss.top_down_users(now - 86400)
            await self._notify(fmt_daily_report(sc.name, stats, down_events, top_users, report_date))

    async def _notify(self, text: str) -> None:
        try:
            await self.bot.send_message(
                chat_id=self.cfg.telegram.group_chat_id,
                text=text,
                parse_mode="HTML",
            )
        except Exception:
            log.exception("Gagal kirim notifikasi ke grup")
