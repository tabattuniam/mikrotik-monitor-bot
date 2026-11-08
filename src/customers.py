"""Customer directory — fetch from Google Drive CSV (auto-refresh).

Format CSV dari Sisbro (atau export billing serupa):
  Header utama yang dipakai: Username, Nama, Telepon, ODP, Area, Paket, Status,
                             Alamat, Desa, Kecamatan, Kota, Jatuh Tempo
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import re
import urllib.request
from dataclasses import dataclass
from typing import Optional

log = logging.getLogger(__name__)


@dataclass
class Customer:
    username: str
    name: str
    phone: str
    odp: str
    area: str
    paket: str
    status: str
    alamat: str
    desa: str
    kecamatan: str
    kota: str
    jatuh_tempo: str


def _clean(value: str) -> str:
    """Bersihkan field — strip whitespace + handle Excel formula syntax ="...".

    Sisbro export number kadang pakai format `="08123..."` supaya Excel preserve
    leading zero. Kita unwrap supaya tampil rapi.
    """
    if value is None:
        return ""
    v = value.strip()
    m = re.match(r'^="(.*)"$', v)
    if m:
        return m.group(1)
    return v


EDITABLE_FIELDS = {"name", "phone", "odp", "area", "paket", "status", "alamat", "desa", "kecamatan", "kota", "jatuh_tempo"}

FIELD_ALIAS: dict[str, str] = {
    "nama": "name",
    "telepon": "phone",
    "hp": "phone",
    "no_hp": "phone",
    "jatuh": "jatuh_tempo",
    "tempo": "jatuh_tempo",
}


def resolve_field(raw: str) -> str | None:
    """Normalkan alias field ke nama canonical. Return None jika tidak valid."""
    f = raw.lower().strip()
    return FIELD_ALIAS.get(f, f) if (f in EDITABLE_FIELDS or f in FIELD_ALIAS) else None


class CustomerDirectory:
    """In-memory directory pelanggan. Refresh periodically dari sumber CSV."""

    def __init__(self, source_url: str, refresh_seconds: int = 6 * 3600):
        self.source_url = source_url
        self.refresh_seconds = refresh_seconds
        self._by_username: dict[str, Customer] = {}
        self._overrides: dict[str, dict[str, str]] = {}
        self._lock = asyncio.Lock()
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def _apply_overrides(self, c: Customer) -> Customer:
        ov = self._overrides.get(c.username.lower())
        if not ov:
            return c
        import dataclasses
        return dataclasses.replace(c, **{k: v for k, v in ov.items() if k in EDITABLE_FIELDS})

    def load_overrides(self, overrides: list[dict]) -> None:
        """Isi override dari rows [{username, field, value}] — dipanggil saat startup."""
        ov: dict[str, dict[str, str]] = {}
        for row in overrides:
            u = row["username"].lower()
            ov.setdefault(u, {})[row["field"]] = row["value"]
        self._overrides = ov

    def set_override(self, username: str, field: str, value: str) -> None:
        u = username.lower()
        self._overrides.setdefault(u, {})[field] = value

    def del_override(self, username: str, field: str) -> bool:
        u = username.lower()
        if u in self._overrides and field in self._overrides[u]:
            del self._overrides[u][field]
            if not self._overrides[u]:
                del self._overrides[u]
            return True
        return False

    def get_overrides_for(self, username: str) -> dict[str, str]:
        return dict(self._overrides.get(username.lower(), {}))

    def get(self, username: str) -> Optional[Customer]:
        # Lookup case-insensitive; coba dengan / tanpa prefix @
        u = username.lower().strip()
        c = None
        if u in self._by_username:
            c = self._by_username[u]
        elif u.startswith("@") and u[1:] in self._by_username:
            c = self._by_username[u[1:]]
        elif not u.startswith("@") and ("@" + u) in self._by_username:
            c = self._by_username["@" + u]
        return self._apply_overrides(c) if c else None

    def search(self, query: str, limit: int = 20) -> list[Customer]:
        q = query.lower().strip()
        hits = []
        for c in self._by_username.values():
            if q in c.username.lower() or q in c.name.lower():
                hits.append(self._apply_overrides(c))
                if len(hits) >= limit:
                    break
        return hits

    def size(self) -> int:
        return len(self._by_username)

    async def refresh_once(self) -> int:
        """Download CSV, parse, replace cache. Returns jumlah pelanggan."""
        log.info("Refreshing customer directory from %s", self.source_url)
        # Pakai urllib di thread (no async http client to avoid adding deps)
        raw = await asyncio.to_thread(self._download)
        new_map = self._parse(raw)
        async with self._lock:
            self._by_username = new_map
        log.info("Customer directory refreshed: %d entries", len(new_map))
        return len(new_map)

    def _download(self) -> bytes:
        req = urllib.request.Request(
            self.source_url,
            headers={"User-Agent": "MikrotikMonitorBot/1.0"},
        )
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.read()

    def _parse(self, raw: bytes) -> dict[str, Customer]:
        text = raw.decode("utf-8-sig", errors="replace")
        # Skip baris "sep=," kalau ada (Excel hint)
        if text.startswith("sep="):
            text = text.split("\n", 1)[1] if "\n" in text else text

        reader = csv.DictReader(io.StringIO(text))
        out: dict[str, Customer] = {}
        for row in reader:
            username = _clean(row.get("Username", ""))
            if not username:
                continue
            c = Customer(
                username=username,
                name=_clean(row.get("Nama", "")),
                phone=_clean(row.get("Telepon", "")),
                odp=_clean(row.get("ODP", "")),
                area=_clean(row.get("Area", "")),
                paket=_clean(row.get("Paket", "")),
                status=_clean(row.get("Status", "")),
                alamat=_clean(row.get("Alamat", "")),
                desa=_clean(row.get("Desa", "")),
                kecamatan=_clean(row.get("Kecamatan", "")),
                kota=_clean(row.get("Kota", "")),
                jatuh_tempo=_clean(row.get("Jatuh Tempo", "")),
            )
            out[c.username.lower()] = c
        return out

    async def start_auto_refresh(self) -> None:
        if self._task is not None:
            return
        try:
            await self.refresh_once()
        except Exception:
            log.exception("Initial customer refresh gagal — bot tetap jalan dengan dir kosong")
        self._task = asyncio.create_task(self._loop(), name="customer-refresh")

    async def stop(self) -> None:
        self._stop.set()
        if self._task:
            await self._task

    async def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self.refresh_seconds)
            except asyncio.TimeoutError:
                pass
            if self._stop.is_set():
                return
            try:
                await self.refresh_once()
            except Exception:
                log.exception("Customer refresh gagal — pakai cache lama")
