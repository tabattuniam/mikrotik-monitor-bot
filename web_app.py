"""Web UI untuk manajemen konfigurasi MikroTik Monitor Bot.

Mengelola server MikroTik dan OLT devices melalui browser.
Jalankan: uvicorn web_app:app --host 127.0.0.1 --port 8096
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

from fastapi import FastAPI, Request, Form
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

sys.path.insert(0, str(Path(__file__).parent))
from src.config_store import ConfigStore
from src.config import load_config
from src.mikrotik import MikrotikClient
from src.olt import OltClient
from src.storage import Storage

CONFIG_YAML = Path(__file__).parent / "configs" / "sektor-a.yaml"
CONFIG_DB   = Path(__file__).parent / "data" / "config.db"
STATE_DB    = Path(__file__).parent / "data" / "sektor-a.db"

app = FastAPI(title="MikroTik Monitor Config")
templates = Jinja2Templates(directory=str(Path(__file__).parent / "web_templates"))

_store: ConfigStore | None = None
_state: Storage | None = None


def get_store() -> ConfigStore:
    global _store
    if _store is None:
        _store = ConfigStore(str(CONFIG_DB))
        # Seed dari YAML saat pertama kali
        try:
            cfg = load_config(str(CONFIG_YAML))
            _store.seed_from_yaml(cfg)
        except Exception:
            pass
    return _store


def get_state() -> Storage:
    global _state
    if _state is None:
        _state = Storage(str(STATE_DB))
    return _state


def flash(request: Request, msg: str, typ: str = "success"):
    return {"msg": msg, "type": typ}


# ── Helpers ────────────────────────────────────────────────────────────────────

async def _test_mikrotik(server: dict) -> tuple[bool, str]:
    from src.config import ServerConfig
    sc = ServerConfig(
        name=server["name"], host=server["host"], port=server["port"],
        username=server["username"], password=server["password"],
        use_tls=bool(server["use_tls"]), timeout=server["timeout"],
    )
    try:
        mt = MikrotikClient(sc)
        secrets, actives = await mt.snapshot()
        return True, f"{len(actives)} online / {len(secrets)} total"
    except Exception as e:
        return False, str(e)


async def _test_olt(olt: dict) -> tuple[bool, str]:
    from src.olt import create_olt_client
    try:
        client = create_olt_client(
            host=olt["host"], port=olt["port"],
            username=olt["username"], password=olt["password"],
            timeout=olt["timeout"], olt_type=olt.get("olt_type", "hioso"),
        )
        onus = await client.fetch_onu_list()
        up = sum(1 for o in onus if o.is_up)
        return True, f"{up} UP / {len(onus)} total ONU"
    except Exception as e:
        msg = str(e)
        if "500" in msg or "Server Error" in msg:
            msg = "HTTP 500 — FRP tunnel harus type=tcp (bukan http). Lihat panduan konfigurasi."
        return False, msg


# ── Dashboard ──────────────────────────────────────────────────────────────────

@app.get("/", response_class=HTMLResponse)
async def dashboard(request: Request):
    store = get_store()
    state = get_state()
    servers = store.list_servers()
    olts = store.list_olts()
    pppoe = state.get_pppoe_stats()
    onu = state.get_onu_stats()
    return templates.TemplateResponse(request=request, name="dashboard.html", context={
        "request": request, "active": "dashboard",
        "servers": servers, "olts": olts,
        "pppoe_stats": pppoe, "onu_stats": onu,
    })


# ── Servers ────────────────────────────────────────────────────────────────────

@app.get("/servers", response_class=HTMLResponse)
async def servers_page(request: Request, flash_msg: str = "", flash_type: str = ""):
    store = get_store()
    servers = store.list_servers()
    olts = store.list_olts()
    f = flash(request, flash_msg, flash_type) if flash_msg else None
    return templates.TemplateResponse(request=request, name="servers.html", context={
        "request": request, "active": "servers",
        "servers": servers, "olts": olts, "flash": f,
    })


@app.get("/servers/add", response_class=HTMLResponse)
async def server_add_form(request: Request):
    return templates.TemplateResponse(request=request, name="server_form.html", context={
        "request": request, "active": "servers", "sv": None, "olts": [],
    })


@app.post("/servers/add")
async def server_add(
    request: Request,
    name: str = Form(...),
    host: str = Form(...),
    port: int = Form(8728),
    username: str = Form(...),
    password: str = Form(...),
    timeout: int = Form(15),
    use_tls: str = Form(""),
):
    store = get_store()
    store.create_server(
        name=name.strip(), host=host.strip(), port=port,
        username=username.strip(), password=password,
        use_tls=bool(use_tls), timeout=timeout,
    )
    return RedirectResponse(f"/servers?flash_msg=Server+'{name}'+berhasil+ditambahkan&flash_type=success", 303)


@app.get("/servers/{sid}/edit", response_class=HTMLResponse)
async def server_edit_form(request: Request, sid: int):
    store = get_store()
    sv = store.get_server(sid)
    if not sv:
        return RedirectResponse("/servers", 303)
    olts = store.list_olts(sid)
    return templates.TemplateResponse(request=request, name="server_form.html", context={
        "request": request, "active": "servers", "sv": sv, "olts": olts,
    })


@app.post("/servers/{sid}/edit")
async def server_edit(
    sid: int,
    name: str = Form(...),
    host: str = Form(...),
    port: int = Form(8728),
    username: str = Form(...),
    password: str = Form(...),
    timeout: int = Form(15),
    use_tls: str = Form(""),
    enabled: str = Form(""),
):
    get_store().update_server(
        sid, name.strip(), host.strip(), port, username.strip(), password,
        bool(use_tls), timeout, bool(enabled),
    )
    return RedirectResponse(f"/servers?flash_msg=Server+berhasil+diupdate&flash_type=success", 303)


@app.post("/servers/{sid}/delete")
async def server_delete(sid: int):
    store = get_store()
    sv = store.get_server(sid)
    if sv:
        store.delete_server(sid)
    return RedirectResponse(f"/servers?flash_msg=Server+berhasil+dihapus&flash_type=success", 303)


@app.post("/servers/{sid}/test")
async def server_test(sid: int):
    store = get_store()
    sv = store.get_server(sid)
    if not sv:
        return JSONResponse({"ok": False, "error": "Server tidak ditemukan"})
    ok, msg = await _test_mikrotik(sv)
    return JSONResponse({"ok": ok, "msg": msg, "error": msg if not ok else ""})


# ── OLTs ──────────────────────────────────────────────────────────────────────

@app.get("/olts", response_class=HTMLResponse)
async def olts_page(request: Request, flash_msg: str = "", flash_type: str = ""):
    store = get_store()
    servers = store.list_servers()
    olts = store.list_olts()
    f = flash(request, flash_msg, flash_type) if flash_msg else None
    return templates.TemplateResponse(request=request, name="olts.html", context={
        "request": request, "active": "olts",
        "servers": servers, "olts": olts, "flash": f,
    })


@app.get("/servers/{sid}/olts/add", response_class=HTMLResponse)
async def olt_add_form(request: Request, sid: int):
    store = get_store()
    server = store.get_server(sid)
    if not server:
        return RedirectResponse("/servers", 303)
    return templates.TemplateResponse(request=request, name="olt_form.html", context={
        "request": request, "active": "olts",
        "olt": None, "server": server,
    })


@app.post("/servers/{sid}/olts/add")
async def olt_add(
    sid: int,
    name: str = Form(""),
    host: str = Form(...),
    port: int = Form(3542),
    username: str = Form("admin"),
    password: str = Form("admin"),
    timeout: int = Form(15),
    olt_type: str = Form("hioso"),
):
    get_store().create_olt(
        server_id=sid, name=name.strip(), host=host.strip(),
        port=port, username=username, password=password,
        timeout=timeout, olt_type=olt_type,
    )
    return RedirectResponse(f"/servers/{sid}/edit?flash_msg=OLT+berhasil+ditambahkan&flash_type=success", 303)


@app.get("/olts/{olt_id}/edit", response_class=HTMLResponse)
async def olt_edit_form(request: Request, olt_id: int):
    store = get_store()
    olt = store.get_olt(olt_id)
    if not olt:
        return RedirectResponse("/olts", 303)
    server = store.get_server(olt["server_id"])
    return templates.TemplateResponse(request=request, name="olt_form.html", context={
        "request": request, "active": "olts",
        "olt": olt, "server": server,
    })


@app.post("/olts/{olt_id}/edit")
async def olt_edit(
    olt_id: int,
    name: str = Form(""),
    host: str = Form(...),
    port: int = Form(3542),
    username: str = Form("admin"),
    password: str = Form("admin"),
    timeout: int = Form(15),
    olt_type: str = Form("hioso"),
    enabled: str = Form(""),
):
    store = get_store()
    olt = store.get_olt(olt_id)
    get_store().update_olt(
        olt_id, name.strip(), host.strip(), port,
        username, password, timeout, olt_type, bool(enabled),
    )
    sid = olt["server_id"] if olt else 0
    return RedirectResponse(f"/servers/{sid}/edit?flash_msg=OLT+berhasil+diupdate&flash_type=success", 303)


@app.post("/olts/{olt_id}/delete")
async def olt_delete(olt_id: int):
    store = get_store()
    olt = store.get_olt(olt_id)
    sid = olt["server_id"] if olt else 0
    store.delete_olt(olt_id)
    return RedirectResponse(f"/servers/{sid}/edit?flash_msg=OLT+berhasil+dihapus&flash_type=success", 303)


@app.post("/olts/{olt_id}/test")
async def olt_test(olt_id: int):
    store = get_store()
    olt = store.get_olt(olt_id)
    if not olt:
        return JSONResponse({"ok": False, "error": "OLT tidak ditemukan"})
    ok, msg = await _test_olt(olt)
    return JSONResponse({"ok": ok, "msg": msg, "error": msg if not ok else ""})


# ── PPPoE Status ──────────────────────────────────────────────────────────────

@app.get("/pppoe", response_class=HTMLResponse)
async def pppoe_page(request: Request):
    import sqlite3 as _sqlite3
    con = _sqlite3.connect(str(STATE_DB))
    con.row_factory = _sqlite3.Row
    rows = con.execute(
        "SELECT name, is_online, last_address, last_mac FROM pppoe_state ORDER BY is_online DESC, name"
    ).fetchall()
    con.close()
    all_rows = [dict(r) for r in rows]
    online_list = [r for r in all_rows if r["is_online"]]
    offline_list = [r for r in all_rows if not r["is_online"]]
    return templates.TemplateResponse(request=request, name="pppoe.html", context={
        "request": request, "active": "pppoe",
        "total": len(all_rows), "online": len(online_list), "offline": len(offline_list),
        "online_list": online_list, "offline_list": offline_list,
    })


# ── Peta ONU ──────────────────────────────────────────────────────────────────

@app.get("/peta-onu", response_class=HTMLResponse)
async def peta_onu_page(request: Request, flash_msg: str = "", flash_type: str = ""):
    store = get_store()
    state = get_state()
    servers = store.list_servers()
    maps = store.list_onu_maps()
    # Ambil semua pppoe_state dari DB
    import sqlite3 as _sq
    con = _sq.connect(str(STATE_DB)); con.row_factory = _sq.Row
    pppoe_rows = [dict(r) for r in con.execute(
        "SELECT name, is_online, last_mac FROM pppoe_state ORDER BY name"
    ).fetchall()]
    onu_rows = [dict(r) for r in con.execute(
        "SELECT port, is_up, onu_name, mac, rx_power FROM onu_state ORDER BY port"
    ).fetchall()]
    con.close()
    # Buat dict mapping pppoe_name → mapping data untuk tampilan
    map_dict = {m["pppoe_name"]: m for m in maps}
    f = {"msg": flash_msg, "type": flash_type} if flash_msg else None
    return templates.TemplateResponse(request=request, name="peta_onu.html", context={
        "request": request, "active": "peta_onu",
        "servers": servers, "pppoe_rows": pppoe_rows,
        "onu_rows": onu_rows, "map_dict": map_dict, "flash": f,
    })


@app.post("/peta-onu/simpan")
async def peta_onu_simpan(
    pppoe_name: str = Form(...),
    server_name: str = Form(...),
    onu_port: str = Form(...),
):
    get_store().upsert_onu_map(pppoe_name.strip(), server_name.strip(), onu_port.strip())
    return RedirectResponse(f"/peta-onu?flash_msg=Peta+disimpan:+{pppoe_name}+→+{onu_port}&flash_type=success", 303)


@app.post("/peta-onu/hapus")
async def peta_onu_hapus(
    pppoe_name: str = Form(...),
    server_name: str = Form(...),
):
    get_store().delete_onu_map(pppoe_name.strip(), server_name.strip())
    return RedirectResponse(f"/peta-onu?flash_msg=Peta+{pppoe_name}+dihapus&flash_type=success", 303)


@app.get("/api/onu-live")
async def api_onu_live(server_id: int | None = None):
    """Ambil data ONU langsung dari OLT (real-time) untuk dropdown."""
    store = get_store()
    results = []
    olt_rows = store.list_olts(server_id) if server_id else store.list_olts()
    for olt_row in olt_rows:
        if not olt_row.get("enabled"):
            continue
        try:
            from src.olt import create_olt_client
            client = create_olt_client(
                host=olt_row["host"], port=olt_row["port"],
                username=olt_row["username"], password=olt_row["password"],
                timeout=olt_row["timeout"], olt_type=olt_row.get("olt_type", "hioso"),
            )
            onus = await client.fetch_onu_list()
            for o in onus:
                results.append({
                    "port": o.port, "name": o.name, "mac": o.mac,
                    "status": "up" if o.is_up else "down",
                    "rx_power": o.rx_power,
                    "server_name": olt_row.get("server_name", ""),
                })
        except Exception as e:
            results.append({"error": str(e), "server_name": olt_row.get("server_name", "")})
    return JSONResponse(results)


# ── Bot Control ───────────────────────────────────────────────────────────────

@app.get("/api/bot-status")
async def bot_status():
    from src.monitor import Monitor
    paused = Monitor.is_paused()
    return JSONResponse({"paused": paused})

@app.post("/bot/pause")
async def bot_pause():
    from src.monitor import Monitor
    Monitor.set_paused(True)
    return JSONResponse({"ok": True, "paused": True})

@app.post("/bot/resume")
async def bot_resume():
    from src.monitor import Monitor
    Monitor.set_paused(False)
    return JSONResponse({"ok": True, "paused": False})


# ── Sinkron ONU ↔ PPPoE ───────────────────────────────────────────────────────

@app.post("/sinkron")
async def sinkron_onu(dry_run: bool = False):
    """MAC matching: PPPoE actives ↔ ONU list → simpan ke pppoe_onu_map."""
    store = get_store()
    servers = [s for s in store.list_servers() if s["enabled"]]
    olts = [o for o in store.list_olts() if o["enabled"]]

    # Bangun MAC → (pppoe_name, server_name) dari semua server MikroTik
    mac_to_pppoe: dict[str, tuple[str, str]] = {}
    errors: list[str] = []
    for sv in servers:
        try:
            from src.config import ServerConfig
            sc = ServerConfig(
                name=sv["name"], host=sv["host"], port=sv["port"],
                username=sv["username"], password=sv["password"],
                use_tls=bool(sv["use_tls"]), timeout=sv["timeout"],
            )
            from src.mikrotik import MikrotikClient
            mt = MikrotikClient(sc)
            _, actives = await mt.snapshot()
            for a in actives:
                if a.caller_id:
                    mac_norm = a.caller_id.upper().replace("-", ":").strip()
                    mac_to_pppoe[mac_norm] = (a.name, sv["name"])
        except Exception as e:
            errors.append(f"{sv['name']}: {e}")

    # Ambil ONU list dari semua OLT, cocokkan MAC
    matched = []
    no_match = []
    for olt_row in olts:
        try:
            from src.olt import create_olt_client
            client = create_olt_client(
                host=olt_row["host"], port=olt_row["port"],
                username=olt_row["username"], password=olt_row["password"],
                timeout=olt_row["timeout"], olt_type=olt_row.get("olt_type", "hioso"),
            )
            onus = await client.fetch_onu_list()
            for onu in onus:
                mac = onu.mac.upper().replace("-", ":").strip() if onu.mac else ""
                if not mac or mac in ("00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"):
                    continue
                entry = mac_to_pppoe.get(mac)
                if entry:
                    pppoe_name, server_name = entry
                    if not dry_run:
                        store.upsert_onu_map(pppoe_name, server_name, onu.port)
                    matched.append({"port": onu.port, "pppoe": pppoe_name, "server": server_name})
                else:
                    no_match.append({"port": onu.port, "mac": onu.mac})
        except Exception as e:
            errors.append(f"OLT {olt_row.get('name', olt_row['host'])}: {e}")

    return JSONResponse({
        "ok": True,
        "matched": len(matched),
        "no_match": len(no_match),
        "items": matched,
        "errors": errors,
    })


# ── Logs ──────────────────────────────────────────────────────────────────────

@app.get("/logs", response_class=HTMLResponse)
async def logs_page(request: Request):
    log_file = Path(__file__).parent / "data" / "sektor-a.log"
    lines: list[str] = []
    if log_file.exists():
        with open(log_file, "r") as f:
            all_lines = f.readlines()
            lines = all_lines[-100:]  # 100 baris terakhir
        lines = list(reversed(lines))
    return templates.TemplateResponse(request=request, name="logs.html", context={
        "request": request, "active": "logs", "lines": lines,
    })
