"""Background poller — deteksi PPPoE up/down dan kirim notifikasi ke Telegram."""
from __future__ import annotations

import asyncio
import logging
import time

from aiogram import Bot

from .config import AppConfig
from .customers import CustomerDirectory
from .formatter import (
    fmt_down_alert,
    fmt_iface_down,
    fmt_iface_up,
    fmt_internet_down,
    fmt_internet_up,
    fmt_up_alert,
)
from .mikrotik import MikrotikClient
from .storage import Storage

log = logging.getLogger(__name__)


class Monitor:
    def __init__(
        self,
        cfg: AppConfig,
        mt: MikrotikClient,
        storage: Storage,
        bot: Bot,
        directory: CustomerDirectory,
    ):
        self.cfg = cfg
        self.mt = mt
        self.storage = storage
        self.bot = bot
        self.directory = directory
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="pppoe-monitor")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _run(self) -> None:
        interval = self.cfg.monitor.poll_interval_seconds
        log.info("Monitor started — interval=%ds, grace=%ds", interval, self.cfg.monitor.down_grace_seconds)
        while not self._stop.is_set():
            try:
                await self._tick()
            except Exception:
                log.exception("Monitor tick PPPoE gagal")
            try:
                await self._tick_health()
            except Exception:
                log.exception("Monitor tick health gagal")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=interval)
            except asyncio.TimeoutError:
                pass

    async def _tick(self) -> None:
        secrets, actives = await self.mt.snapshot()
        active_by_name = {a.name: a for a in actives}
        secret_by_name = {s.name: s for s in secrets}
        now = int(time.time())

        for name, secret in secret_by_name.items():
            if secret.disabled:
                continue
            active = active_by_name.get(name)
            is_online = active is not None
            prev = self.storage.get_state(name)

            if prev is None:
                self.storage.upsert_state(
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
                self.storage.upsert_state(
                    name=name,
                    is_online=is_online,
                    ts=now,
                    last_address=active.address if active else prev["last_address"],
                    notified_state=None,
                )
                self.storage.log_event(name, "up" if is_online else "down", now)
                last_change = now
                was_online = is_online

            if is_online and last_notified != 1:
                if self.cfg.monitor.notify_on_up:
                    customer = self.directory.get(name)
                    await self._notify(fmt_up_alert(secret, active, customer))
                self.storage.mark_notified(name, 1)
                continue

            if not is_online and last_notified != 0:
                if (now - last_change) >= self.cfg.monitor.down_grace_seconds:
                    if self.cfg.monitor.notify_on_down:
                        customer = self.directory.get(name)
                        await self._notify(
                            fmt_down_alert(secret, prev["last_address"], last_change, customer)
                        )
                    self.storage.mark_notified(name, 0)

    async def _tick_health(self) -> None:
        if not self.cfg.health.enabled:
            return
        ifaces, defaults = await self.mt.snapshot_health()
        now = int(time.time())

        # --- Interface monitoring ---
        if self.cfg.health.notify_interface:
            allowed_types = set(self.cfg.health.interface_types)
            for iface in ifaces:
                if iface.disabled:
                    continue
                if allowed_types and iface.type not in allowed_types:
                    continue
                is_up = iface.running
                prev = self.storage.get_iface_state(iface.name)

                if prev is None:
                    # Baseline pertama — catat tanpa kirim notif
                    self.storage.upsert_iface_state(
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
                    self.storage.upsert_iface_state(
                        name=iface.name,
                        is_up=is_up,
                        ts=now,
                        notified_state=None,
                        ever_up=ever_up,
                    )

                # Kirim notif HANYA kalau interface ini pernah running (skip yg belum pernah dipakai)
                if not ever_up:
                    continue

                if is_up and last_notified != 1:
                    await self._notify(fmt_iface_up(iface.name, self.cfg.instance_name))
                    self.storage.mark_iface_notified(iface.name, 1)
                elif not is_up and last_notified != 0:
                    await self._notify(fmt_iface_down(iface.name, self.cfg.instance_name))
                    self.storage.mark_iface_notified(iface.name, 0)

        # --- Internet monitoring (default route active) ---
        if self.cfg.health.notify_internet and defaults:
            # Anggap internet UP kalau ADA default route yang active
            up_routes = [d for d in defaults if d.active]
            is_up = len(up_routes) > 0
            gateway = (up_routes[0].gateway if up_routes else defaults[0].gateway) or "-"
            prev = self.storage.get_sys_state("internet")

            if prev is None:
                self.storage.upsert_sys_state("internet", is_up, now, int(is_up), gateway)
            else:
                was_up = bool(prev["is_up"])
                last_notified = prev["last_notified_state"]
                if is_up != was_up:
                    self.storage.upsert_sys_state("internet", is_up, now, None, gateway)
                if is_up and last_notified != 1:
                    await self._notify(fmt_internet_up(self.cfg.instance_name, gateway))
                    self.storage.mark_sys_notified("internet", 1)
                elif not is_up and last_notified != 0:
                    await self._notify(fmt_internet_down(self.cfg.instance_name, gateway))
                    self.storage.mark_sys_notified("internet", 0)

    async def _notify(self, text: str) -> None:
        try:
            await self.bot.send_message(
                chat_id=self.cfg.telegram.group_chat_id,
                text=text,
                parse_mode="HTML",
            )
        except Exception:
            log.exception("Gagal kirim notifikasi ke grup")
