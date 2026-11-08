"""SQLite storage untuk menyimpan state online/offline pelanggan.

Cukup ringan — 1 tabel saja. State dipakai monitor untuk deteksi transisi up/down.
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path


SCHEMA = """
CREATE TABLE IF NOT EXISTS customer_override (
    username TEXT NOT NULL,
    field    TEXT NOT NULL,
    value    TEXT NOT NULL,
    PRIMARY KEY (username, field)
);

CREATE TABLE IF NOT EXISTS pppoe_state (
    name TEXT PRIMARY KEY,
    is_online INTEGER NOT NULL,
    last_change_ts INTEGER NOT NULL,
    last_notified_state INTEGER,
    last_address TEXT
);

CREATE TABLE IF NOT EXISTS event_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    event TEXT NOT NULL,       -- 'up' / 'down'
    ts INTEGER NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_event_log_name_ts ON event_log(name, ts);

CREATE TABLE IF NOT EXISTS interface_state (
    name TEXT PRIMARY KEY,
    is_up INTEGER NOT NULL,            -- 1=running, 0=not running
    last_change_ts INTEGER NOT NULL,
    last_notified_state INTEGER,
    ever_up INTEGER NOT NULL DEFAULT 0 -- pernah running? cegah alert palsu untuk port yang belum dipakai
);

CREATE TABLE IF NOT EXISTS system_state (
    key TEXT PRIMARY KEY,              -- 'internet'
    is_up INTEGER NOT NULL,
    last_change_ts INTEGER NOT NULL,
    last_notified_state INTEGER,
    detail TEXT                        -- e.g. nama gateway terakhir
);

CREATE TABLE IF NOT EXISTS onu_state (
    port TEXT PRIMARY KEY,             -- e.g. "0/1:6"
    is_up INTEGER NOT NULL,
    onu_name TEXT DEFAULT '',
    mac TEXT DEFAULT '',
    rx_power TEXT DEFAULT '--',
    last_change_ts INTEGER NOT NULL,
    last_notified_state INTEGER
);
"""


class Storage:
    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self.db_path = db_path
        with self._conn() as c:
            c.executescript(SCHEMA)
            # Migrasi: tambah kolom baru yang mungkin belum ada
            cols = {r[1] for r in c.execute("PRAGMA table_info(pppoe_state)")}
            if "last_mac" not in cols:
                c.execute("ALTER TABLE pppoe_state ADD COLUMN last_mac TEXT")

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
        finally:
            conn.close()

    def get_state(self, name: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT name, is_online, last_change_ts, last_notified_state, last_address, last_mac "
                "FROM pppoe_state WHERE name = ?",
                (name,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_state(
        self,
        name: str,
        is_online: bool,
        ts: int,
        last_address: str | None,
        notified_state: int | None,
        last_mac: str | None = None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO pppoe_state(name, is_online, last_change_ts, last_notified_state, last_address, last_mac)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    is_online = excluded.is_online,
                    last_change_ts = excluded.last_change_ts,
                    last_notified_state = COALESCE(excluded.last_notified_state, pppoe_state.last_notified_state),
                    last_address = COALESCE(excluded.last_address, pppoe_state.last_address),
                    last_mac = COALESCE(excluded.last_mac, pppoe_state.last_mac)
                """,
                (name, int(is_online), ts, notified_state, last_address, last_mac),
            )

    def mark_notified(self, name: str, notified_state: int) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE pppoe_state SET last_notified_state = ? WHERE name = ?",
                (notified_state, name),
            )

    def log_event(self, name: str, event: str, ts: int) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO event_log(name, event, ts) VALUES (?, ?, ?)",
                (name, event, ts),
            )

    # ---- interface_state ----
    def get_iface_state(self, name: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT name, is_up, last_change_ts, last_notified_state, ever_up "
                "FROM interface_state WHERE name = ?",
                (name,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_iface_state(
        self,
        name: str,
        is_up: bool,
        ts: int,
        notified_state: int | None,
        ever_up: bool,
    ) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO interface_state(name, is_up, last_change_ts, last_notified_state, ever_up)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(name) DO UPDATE SET
                    is_up = excluded.is_up,
                    last_change_ts = excluded.last_change_ts,
                    last_notified_state = COALESCE(excluded.last_notified_state, interface_state.last_notified_state),
                    ever_up = MAX(excluded.ever_up, interface_state.ever_up)
                """,
                (name, int(is_up), ts, notified_state, int(ever_up)),
            )

    def mark_iface_notified(self, name: str, notified_state: int) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE interface_state SET last_notified_state = ? WHERE name = ?",
                (notified_state, name),
            )

    # ---- system_state (internet, dll) ----
    def get_sys_state(self, key: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT key, is_up, last_change_ts, last_notified_state, detail "
                "FROM system_state WHERE key = ?",
                (key,),
            ).fetchone()
            return dict(row) if row else None

    def upsert_sys_state(
        self,
        key: str,
        is_up: bool,
        ts: int,
        notified_state: int | None,
        detail: str | None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO system_state(key, is_up, last_change_ts, last_notified_state, detail)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    is_up = excluded.is_up,
                    last_change_ts = excluded.last_change_ts,
                    last_notified_state = COALESCE(excluded.last_notified_state, system_state.last_notified_state),
                    detail = COALESCE(excluded.detail, system_state.detail)
                """,
                (key, int(is_up), ts, notified_state, detail),
            )

    def mark_sys_notified(self, key: str, notified_state: int) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE system_state SET last_notified_state = ? WHERE key = ?",
                (notified_state, key),
            )

    # ---- stats for reports ----
    def get_pppoe_stats(self, prefix: str = "") -> dict:
        with self._conn() as c:
            if prefix:
                row = c.execute(
                    "SELECT COUNT(*) as total, SUM(is_online) as online, SUM(1-is_online) as offline "
                    "FROM pppoe_state WHERE name LIKE ?", (prefix + "%",)
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT COUNT(*) as total, SUM(is_online) as online, SUM(1-is_online) as offline "
                    "FROM pppoe_state"
                ).fetchone()
            return {"total": row["total"] or 0, "online": row["online"] or 0, "offline": row["offline"] or 0}

    def count_events_since(self, since_ts: int, event: str, prefix: str = "") -> int:
        with self._conn() as c:
            if prefix:
                row = c.execute(
                    "SELECT COUNT(*) as cnt FROM event_log WHERE ts >= ? AND event = ? AND name LIKE ?",
                    (since_ts, event, prefix + "%"),
                ).fetchone()
            else:
                row = c.execute(
                    "SELECT COUNT(*) as cnt FROM event_log WHERE ts >= ? AND event = ?",
                    (since_ts, event),
                ).fetchone()
            return row["cnt"] if row else 0

    def top_down_users(self, since_ts: int, limit: int = 5, prefix: str = "") -> list[dict]:
        with self._conn() as c:
            if prefix:
                rows = c.execute(
                    "SELECT name, COUNT(*) as cnt FROM event_log "
                    "WHERE ts >= ? AND event = 'down' AND name LIKE ? "
                    "GROUP BY name ORDER BY cnt DESC LIMIT ?",
                    (since_ts, prefix + "%", limit),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT name, COUNT(*) as cnt FROM event_log "
                    "WHERE ts >= ? AND event = 'down' "
                    "GROUP BY name ORDER BY cnt DESC LIMIT ?",
                    (since_ts, limit),
                ).fetchall()
            result = []
            for r in rows:
                name = r["name"]
                if prefix and name.startswith(prefix):
                    name = name[len(prefix):]
                result.append({"name": name, "cnt": r["cnt"]})
            return result


    # ---- onu_state ----
    def get_onu_state(self, port: str) -> dict | None:
        with self._conn() as c:
            row = c.execute(
                "SELECT port, is_up, onu_name, mac, rx_power, last_change_ts, last_notified_state "
                "FROM onu_state WHERE port = ?",
                (port,),
            ).fetchone()
            return dict(row) if row else None

    def list_onu_states(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute(
                "SELECT port, is_up, onu_name, mac, rx_power, last_change_ts, last_notified_state "
                "FROM onu_state ORDER BY port"
            ).fetchall()
            return [dict(r) for r in rows]

    def upsert_onu_state(
        self,
        port: str,
        is_up: bool,
        onu_name: str,
        mac: str,
        rx_power: str,
        ts: int,
        notified_state: int | None,
    ) -> None:
        with self._conn() as c:
            c.execute(
                """
                INSERT INTO onu_state(port, is_up, onu_name, mac, rx_power, last_change_ts, last_notified_state)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(port) DO UPDATE SET
                    is_up = excluded.is_up,
                    onu_name = excluded.onu_name,
                    mac = excluded.mac,
                    rx_power = excluded.rx_power,
                    last_change_ts = excluded.last_change_ts,
                    last_notified_state = COALESCE(excluded.last_notified_state, onu_state.last_notified_state)
                """,
                (port, int(is_up), onu_name, mac, rx_power, ts, notified_state),
            )

    def mark_onu_notified(self, port: str, notified_state: int) -> None:
        with self._conn() as c:
            c.execute(
                "UPDATE onu_state SET last_notified_state = ? WHERE port = ?",
                (notified_state, port),
            )

    def get_pppoe_macs(self, server_prefix: str = "") -> set[str]:
        """Return set of normalized MACs dari pppoe_state (untuk cross-ref ONU)."""
        with self._conn() as c:
            if server_prefix:
                rows = c.execute(
                    "SELECT last_mac FROM pppoe_state WHERE name LIKE ? AND last_mac IS NOT NULL",
                    (server_prefix + "%",),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT last_mac FROM pppoe_state WHERE last_mac IS NOT NULL"
                ).fetchall()
        return {r["last_mac"].upper().replace("-", ":").strip() for r in rows}

    # ---- customer_override ----
    def upsert_customer_override(self, username: str, field: str, value: str) -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO customer_override(username, field, value) VALUES(?,?,?) "
                "ON CONFLICT(username, field) DO UPDATE SET value=excluded.value",
                (username.lower(), field, value),
            )

    def delete_customer_override(self, username: str, field: str) -> bool:
        with self._conn() as c:
            cur = c.execute(
                "DELETE FROM customer_override WHERE username=? AND field=?",
                (username.lower(), field),
            )
            return cur.rowcount > 0

    def list_customer_overrides(self, username: str | None = None) -> list[dict]:
        with self._conn() as c:
            if username is not None:
                rows = c.execute(
                    "SELECT username, field, value FROM customer_override WHERE username=? ORDER BY field",
                    (username.lower(),),
                ).fetchall()
            else:
                rows = c.execute(
                    "SELECT username, field, value FROM customer_override ORDER BY username, field"
                ).fetchall()
            return [dict(r) for r in rows]

    def get_onu_stats(self) -> dict:
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) as total, SUM(is_up) as up_count, SUM(1-is_up) as down_count "
                "FROM onu_state"
            ).fetchone()
            return {
                "total": row["total"] or 0,
                "up": row["up_count"] or 0,
                "down": row["down_count"] or 0,
            }


class ServerStorage:
    """Proxy Storage yang namespace semua key dengan nama server."""

    def __init__(self, storage: Storage, server_name: str):
        self._s = storage
        self._p = server_name + ":"

    def get_state(self, name: str) -> dict | None:
        return self._s.get_state(self._p + name)

    def upsert_state(
        self, name: str, is_online: bool, ts: int, last_address: str | None, notified_state: int | None,
        last_mac: str | None = None,
    ) -> None:
        return self._s.upsert_state(self._p + name, is_online, ts, last_address, notified_state, last_mac)

    def mark_notified(self, name: str, notified_state: int) -> None:
        return self._s.mark_notified(self._p + name, notified_state)

    def log_event(self, name: str, event: str, ts: int) -> None:
        return self._s.log_event(self._p + name, event, ts)

    def get_iface_state(self, name: str) -> dict | None:
        return self._s.get_iface_state(self._p + name)

    def upsert_iface_state(
        self, name: str, is_up: bool, ts: int, notified_state: int | None, ever_up: bool
    ) -> None:
        return self._s.upsert_iface_state(self._p + name, is_up, ts, notified_state, ever_up)

    def mark_iface_notified(self, name: str, notified_state: int) -> None:
        return self._s.mark_iface_notified(self._p + name, notified_state)

    def get_sys_state(self, key: str) -> dict | None:
        return self._s.get_sys_state(self._p + key)

    def upsert_sys_state(
        self, key: str, is_up: bool, ts: int, notified_state: int | None, detail: str | None
    ) -> None:
        return self._s.upsert_sys_state(self._p + key, is_up, ts, notified_state, detail)

    def mark_sys_notified(self, key: str, notified_state: int) -> None:
        return self._s.mark_sys_notified(self._p + key, notified_state)

    def get_pppoe_stats(self) -> dict:
        return self._s.get_pppoe_stats(self._p)

    def count_events_since(self, since_ts: int, event: str) -> int:
        return self._s.count_events_since(since_ts, event, self._p)

    def top_down_users(self, since_ts: int, limit: int = 5) -> list[dict]:
        return self._s.top_down_users(since_ts, limit, self._p)
