"""Config store — SQLite untuk menyimpan konfigurasi server MikroTik dan OLT.

Terpisah dari state DB (storage.py). Digunakan oleh web UI dan dibaca oleh bot.
"""
from __future__ import annotations

import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS pppoe_onu_map (
    pppoe_name  TEXT NOT NULL,
    server_name TEXT NOT NULL,
    onu_port    TEXT NOT NULL,
    linked_at   INTEGER NOT NULL,
    PRIMARY KEY (pppoe_name, server_name)
);

CREATE TABLE IF NOT EXISTS mt_servers (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    name     TEXT NOT NULL,
    host     TEXT NOT NULL,
    port     INTEGER NOT NULL DEFAULT 8728,
    username TEXT NOT NULL,
    password TEXT NOT NULL,
    use_tls  INTEGER NOT NULL DEFAULT 0,
    timeout  INTEGER NOT NULL DEFAULT 15,
    enabled  INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS olt_devices (
    id        INTEGER PRIMARY KEY AUTOINCREMENT,
    server_id INTEGER NOT NULL REFERENCES mt_servers(id) ON DELETE CASCADE,
    name      TEXT NOT NULL DEFAULT '',
    host      TEXT NOT NULL,
    port      INTEGER NOT NULL DEFAULT 3542,
    username  TEXT NOT NULL DEFAULT 'admin',
    password  TEXT NOT NULL DEFAULT 'admin',
    timeout   INTEGER NOT NULL DEFAULT 15,
    olt_type  TEXT NOT NULL DEFAULT 'hioso',
    enabled   INTEGER NOT NULL DEFAULT 1,
    created_at INTEGER NOT NULL
);
"""


class ConfigStore:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with self._conn() as c:
            c.executescript(SCHEMA)

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    # ── Servers ──────────────────────────────────────────────────────────────

    def list_servers(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM mt_servers ORDER BY id"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_server(self, server_id: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM mt_servers WHERE id=?", (server_id,)).fetchone()
            return dict(row) if row else None

    def create_server(self, name: str, host: str, port: int, username: str, password: str,
                      use_tls: bool = False, timeout: int = 15) -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO mt_servers(name,host,port,username,password,use_tls,timeout,enabled,created_at)"
                " VALUES(?,?,?,?,?,?,?,1,?)",
                (name, host, port, username, password, int(use_tls), timeout, int(time.time()))
            )
            return cur.lastrowid

    def update_server(self, server_id: int, name: str, host: str, port: int, username: str,
                      password: str, use_tls: bool, timeout: int, enabled: bool) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE mt_servers SET name=?,host=?,port=?,username=?,password=?,"
                "use_tls=?,timeout=?,enabled=? WHERE id=?",
                (name, host, port, username, password, int(use_tls), timeout, int(enabled), server_id)
            )

    def delete_server(self, server_id: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM mt_servers WHERE id=?", (server_id,))

    def toggle_server(self, server_id: int, enabled: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE mt_servers SET enabled=? WHERE id=?", (int(enabled), server_id))

    # ── OLT Devices ──────────────────────────────────────────────────────────

    def list_olts(self, server_id: int | None = None) -> list[dict]:
        with self._conn() as c:
            if server_id is not None:
                rows = c.execute(
                    "SELECT o.*, s.name as server_name FROM olt_devices o"
                    " JOIN mt_servers s ON s.id=o.server_id WHERE o.server_id=? ORDER BY o.id",
                    (server_id,)
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT o.*, s.name as server_name FROM olt_devices o"
                    " JOIN mt_servers s ON s.id=o.server_id ORDER BY o.server_id, o.id"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_olt(self, olt_id: int) -> dict | None:
        with self._conn() as c:
            row = c.execute("SELECT * FROM olt_devices WHERE id=?", (olt_id,)).fetchone()
            return dict(row) if row else None

    def create_olt(self, server_id: int, name: str, host: str, port: int,
                   username: str, password: str, timeout: int = 15,
                   olt_type: str = "hioso") -> int:
        with self._conn() as c:
            cur = c.execute(
                "INSERT INTO olt_devices(server_id,name,host,port,username,password,timeout,olt_type,enabled,created_at)"
                " VALUES(?,?,?,?,?,?,?,?,1,?)",
                (server_id, name, host, port, username, password, timeout, olt_type, int(time.time()))
            )
            return cur.lastrowid

    def update_olt(self, olt_id: int, name: str, host: str, port: int,
                   username: str, password: str, timeout: int, olt_type: str, enabled: bool) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE olt_devices SET name=?,host=?,port=?,username=?,password=?,"
                "timeout=?,olt_type=?,enabled=? WHERE id=?",
                (name, host, port, username, password, timeout, olt_type, int(enabled), olt_id)
            )

    def delete_olt(self, olt_id: int) -> None:
        with self._conn() as c:
            c.execute("DELETE FROM olt_devices WHERE id=?", (olt_id,))

    # ── Seed from YAML ────────────────────────────────────────────────────────

    # ── PPPoE ↔ ONU Mapping ──────────────────────────────────────────────────

    def list_onu_maps(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM pppoe_onu_map ORDER BY server_name, pppoe_name").fetchall()
            return [dict(r) for r in rows]

    def get_onu_map(self, pppoe_name: str, server_name: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM pppoe_onu_map WHERE pppoe_name=? AND server_name=?",
                (pppoe_name, server_name)
            ).fetchone()
            return dict(row) if row else None

    def get_onu_map_by_pppoe(self, pppoe_name: str) -> dict | None:
        """Cari mapping by pppoe_name saja (tanpa perlu tahu server_name)."""
        with self._conn() as c:
            row = c.execute(
                "SELECT * FROM pppoe_onu_map WHERE pppoe_name=? LIMIT 1",
                (pppoe_name,)
            ).fetchone()
            return dict(row) if row else None

    def upsert_onu_map(self, pppoe_name: str, server_name: str, onu_port: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO pppoe_onu_map(pppoe_name, server_name, onu_port, linked_at)"
                " VALUES(?,?,?,?)"
                " ON CONFLICT(pppoe_name, server_name) DO UPDATE SET onu_port=excluded.onu_port, linked_at=excluded.linked_at",
                (pppoe_name, server_name, onu_port, int(time.time()))
            )

    def delete_onu_map(self, pppoe_name: str, server_name: str) -> None:
        with self._conn() as c:
            c.execute(
                "DELETE FROM pppoe_onu_map WHERE pppoe_name=? AND server_name=?",
                (pppoe_name, server_name)
            )

    # ── Seed from YAML ────────────────────────────────────────────────────────

    def seed_from_yaml(self, cfg) -> None:
        """Isi config DB dari AppConfig (YAML) jika DB masih kosong."""
        if self.list_servers():
            return  # sudah ada data
        for sc in cfg.servers:
            sid = self.create_server(
                name=sc.name, host=sc.host, port=sc.port,
                username=sc.username, password=sc.password,
                use_tls=sc.use_tls, timeout=sc.timeout,
            )
            # OLT global lama → assign ke server pertama saja
            if cfg.olt and cfg.olt.enabled and sid == 1:
                self.create_olt(
                    server_id=sid,
                    name=f"OLT {sc.name}",
                    host=cfg.olt.host,
                    port=cfg.olt.port,
                    username=cfg.olt.username,
                    password=cfg.olt.password,
                    timeout=cfg.olt.timeout,
                    olt_type=cfg.olt.olt_type,
                )
