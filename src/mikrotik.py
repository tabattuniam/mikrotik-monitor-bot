"""Mikrotik RouterOS API client.

Kompatibel dengan RouterOS v6 dan v7 — keduanya menggunakan API protocol yang sama
di port 8728 (plain) atau 8729 (TLS).
"""
from __future__ import annotations

import asyncio
import logging
import ssl
from dataclasses import dataclass

from librouteros import connect
from librouteros.exceptions import TrapError, FatalError
from librouteros.login import plain, token

from .config import ServerConfig

log = logging.getLogger(__name__)


def _s(v) -> str:
    """Coerce nilai field RouterOS API ke string (kadang int untuk field numeric)."""
    if v is None:
        return ""
    return str(v)


def _b(v) -> bool:
    """Coerce ke bool — RouterOS kirim 'true'/'false' string atau bool langsung."""
    if isinstance(v, bool):
        return v
    return str(v).lower() == "true"


@dataclass
class PppSecret:
    """Entry pada /ppp secret — daftar pelanggan terdaftar."""
    name: str
    comment: str
    profile: str
    service: str
    disabled: bool


@dataclass
class PppActive:
    """Entry pada /ppp active — session yang sedang online."""
    name: str
    address: str
    uptime: str
    caller_id: str  # biasanya MAC address client
    service: str


@dataclass
class Interface:
    """Entry pada /interface — status link physical."""
    name: str
    type: str
    running: bool
    disabled: bool
    mac_address: str
    rx_byte: int
    tx_byte: int


@dataclass
class DefaultRoute:
    """Default route 0.0.0.0/0 — indikator internet uplink."""
    gateway: str
    active: bool
    inactive: bool
    dynamic: bool
    distance: int


class MikrotikClient:
    def __init__(self, cfg: ServerConfig):
        self.cfg = cfg
        self._lock = asyncio.Lock()

    def _connect(self):
        """Buka koneksi sync (librouteros sync).

        Coba metode login `plain` (v6.43+ & v7) lalu fallback ke `token` (v6 lama).
        """
        kwargs = {
            "host": self.cfg.host,
            "port": self.cfg.port,
            "username": self.cfg.username,
            "password": self.cfg.password,
            "timeout": self.cfg.timeout,
        }
        if self.cfg.use_tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            kwargs["ssl_wrapper"] = ctx.wrap_socket

        try:
            return connect(login_method=plain, **kwargs)
        except (TrapError, FatalError) as e:
            log.warning("Plain login gagal (%s), coba token login (RouterOS v6 lama)", e)
            return connect(login_method=token, **kwargs)

    async def _run_sync(self, fn, *args, **kwargs):
        """Jalankan operasi sync librouteros di thread pool, satu koneksi per server."""
        async with self._lock:
            return await asyncio.to_thread(fn, *args, **kwargs)

    def _snapshot_health(self) -> tuple[list[Interface], list[DefaultRoute]]:
        """Ambil status interface + default route dalam 1 koneksi."""
        api = self._connect()
        try:
            iface_rows = list(api.path("/interface"))
            route_rows = list(api.path("/ip/route"))
        finally:
            api.close()
        ifaces = [
            Interface(
                name=_s(r.get("name")),
                type=_s(r.get("type")),
                running=_b(r.get("running")),
                disabled=_b(r.get("disabled")),
                mac_address=_s(r.get("mac-address")),
                rx_byte=int(r.get("rx-byte") or 0),
                tx_byte=int(r.get("tx-byte") or 0),
            )
            for r in iface_rows
        ]
        defaults = [
            DefaultRoute(
                gateway=_s(r.get("gateway")),
                active=_b(r.get("active")),
                inactive=_b(r.get("inactive")),
                dynamic=_b(r.get("dynamic")),
                distance=int(r.get("distance") or 0),
            )
            for r in route_rows
            if _s(r.get("dst-address")) == "0.0.0.0/0"
        ]
        return ifaces, defaults

    async def snapshot_health(self) -> tuple[list[Interface], list[DefaultRoute]]:
        return await self._run_sync(self._snapshot_health)

    def _snapshot(self) -> tuple[list[PppSecret], list[PppActive]]:
        """Ambil PPP secret + active dalam 1 koneksi (lebih ramah ke tunnel)."""
        api = self._connect()
        try:
            secret_rows = list(api.path("/ppp/secret"))
            active_rows = list(api.path("/ppp/active"))
        finally:
            api.close()
        secrets = [
            PppSecret(
                name=_s(r.get("name")),
                comment=_s(r.get("comment")),
                profile=_s(r.get("profile")),
                service=_s(r.get("service")),
                disabled=_b(r.get("disabled")),
            )
            for r in secret_rows
        ]
        actives = [
            PppActive(
                name=_s(r.get("name")),
                address=_s(r.get("address")),
                uptime=_s(r.get("uptime")),
                caller_id=_s(r.get("caller-id")),
                service=_s(r.get("service")),
            )
            for r in active_rows
        ]
        return secrets, actives

    async def snapshot(self) -> tuple[list[PppSecret], list[PppActive]]:
        return await self._run_sync(self._snapshot)

    async def list_secrets(self) -> list[PppSecret]:
        secrets, _ = await self.snapshot()
        return secrets

    async def list_active(self) -> list[PppActive]:
        _, actives = await self.snapshot()
        return actives

    async def find_user(self, query: str) -> tuple[PppSecret | None, PppActive | None]:
        """Cari pelanggan by nama PPP secret atau substring comment/name.

        Returns (secret, active) — active=None berarti offline.
        """
        query_lower = query.lower().strip()
        secrets, actives = await self.snapshot()

        match: PppSecret | None = None
        for s in secrets:
            if s.name.lower() == query_lower:
                match = s
                break
        if match is None:
            for s in secrets:
                if query_lower in s.comment.lower() or query_lower in s.name.lower():
                    match = s
                    break

        if match is None:
            return None, None

        active = next((a for a in actives if a.name == match.name), None)
        return match, active

    # ---- Ping ----

    def _ping(self, address: str, count: int = 4) -> list[dict]:
        api = self._connect()
        try:
            result = list(api("/ping", address=address, count=str(count)))
        finally:
            api.close()
        return result

    async def ping(self, address: str, count: int = 4) -> list[dict]:
        return await self._run_sync(self._ping, address, count)
