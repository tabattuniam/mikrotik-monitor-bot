"""EPON OLT client — mendukung Hioso, Global GL-02, dan C-DATA FD1304E.

Hioso  : Basic Auth, scrape /onuAllPonOnuList.asp (port 3542)
Global : Session-based login ke /sw.cgi (port 80), parse XML/HTML response
C-DATA : Session-based login via web form, scrape halaman ONU status (port 8080/80)
"""
from __future__ import annotations

import asyncio
import base64
import http.cookiejar
import logging
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass

log = logging.getLogger(__name__)


@dataclass
class ONU:
    port: str       # e.g. "0/1:6"
    name: str       # nama yang dikonfigurasi di OLT
    mac: str        # MAC address
    status: str     # "Up" / "Down"
    rx_power: str   # dBm sinyal terima (sisi OLT)
    last_up: str
    last_down: str
    pon_port: str   # e.g. "0/1"
    onu_index: int  # e.g. 6

    @property
    def mac_normalized(self) -> str:
        """MAC uppercase, separator ':'."""
        return self.mac.upper().replace("-", ":").strip()

    @property
    def is_up(self) -> bool:
        return self.status.strip().lower() == "up"


class OltClient:
    def __init__(self, host: str, port: int, username: str, password: str, timeout: int = 15):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._auth = base64.b64encode(f"{username}:{password}".encode()).decode()

    def _base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def _request(self, path: str, data: bytes | None = None) -> str:
        url = f"{self._base_url()}{path}"
        req = urllib.request.Request(url, data=data)
        req.add_header("Authorization", f"Basic {self._auth}")
        req.add_header("User-Agent", "MikrotikMonitorBot/1.0")
        req.add_header("Referer", self._base_url() + "/")
        if data:
            req.add_header("Content-Type", "application/x-www-form-urlencoded")
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return r.read().decode("utf-8", errors="replace")

    def _fetch_onu_list(self) -> list[ONU]:
        html = self._request("/onuAllPonOnuList.asp")
        # Format Hioso: var onutable=new Array('field1','field2',...,\n'field1',...);
        # Setiap baris ONU = 22 field flat, dipisahkan koma
        m = re.search(r"var\s+onutable\s*=\s*new\s+Array\s*\((.*?)\)\s*;", html, re.DOTALL)
        if not m:
            log.warning("OLT: onutable tidak ditemukan dalam respons")
            return []

        # Ambil semua nilai string dari array flat
        all_fields = re.findall(r"'([^']*)'", m.group(1))

        # Setiap ONU = 22 field
        FIELDS_PER_ROW = 22
        onus: list[ONU] = []
        for i in range(0, len(all_fields) - FIELDS_PER_ROW + 1, FIELDS_PER_ROW):
            row = all_fields[i:i + FIELDS_PER_ROW]
            # Field map Hioso HA7304 v2.2.76:
            # 0:port 1:name 2:MAC 3:status 4:fw_ver 5:model
            # 6:max_dist 7:cur_dist 8:? 9:? 10:?
            # 11:tx_power 12:? 13:? 14:? 15:rx_power
            # 16:last_up 17:last_down 18:online_flag 19:uptime 20:pon_num 21:auth
            port = row[0]
            name = row[1]
            mac = row[2]
            status = row[3]
            rx_power = row[15]   # Rx dBm (sisi OLT)
            last_up = row[16]
            last_down = row[17]

            pon_port = port.rsplit(":", 1)[0] if ":" in port else port
            try:
                onu_index = int(port.rsplit(":", 1)[1])
            except (ValueError, IndexError):
                onu_index = 0

            onus.append(ONU(
                port=port,
                name=name,
                mac=mac,
                status=status,
                rx_power=rx_power,
                last_up=last_up,
                last_down=last_down,
                pon_port=pon_port,
                onu_index=onu_index,
            ))
        log.debug("OLT: %d ONU ditemukan", len(onus))
        return onus

    async def fetch_onu_list(self) -> list[ONU]:
        return await asyncio.to_thread(self._fetch_onu_list)

    def _rename_onu(self, pon_port: str, onu_index: int, new_name: str) -> bool:
        """Rename ONU di OLT. Returns True jika berhasil.

        Endpoint Hioso: POST /goform/device dengan parameter cmd=setOnuDesc.
        Jika tidak berhasil, coba fallback ke cmd=setOnuName.
        """
        parts = pon_port.split("/")
        slot = parts[0] if len(parts) > 0 else "0"
        pon_num = parts[1] if len(parts) > 1 else "1"
        clean_name = new_name[:32].strip()

        for cmd in ("setOnuDesc", "setOnuName"):
            payload = urllib.parse.urlencode({
                "cmd": cmd,
                "slotNo": slot,
                "ponNo": pon_num,
                "onuNo": str(onu_index),
                "onuName": clean_name,
                "onuDesc": clean_name,
            }).encode()
            try:
                resp = self._request("/goform/device", data=payload)
                if "error" not in resp.lower()[:300] and len(resp) < 500:
                    log.info("OLT rename %s/%s → '%s' OK (cmd=%s)", pon_port, onu_index, clean_name, cmd)
                    return True
            except Exception as e:
                log.debug("OLT rename cmd=%s gagal: %s", cmd, e)

        log.warning("OLT rename %s/%s gagal semua endpoint", pon_port, onu_index)
        return False

    async def rename_onu(self, pon_port: str, onu_index: int, new_name: str) -> bool:
        return await asyncio.to_thread(self._rename_onu, pon_port, onu_index, new_name)


# ──────────────────────────────────────────────────────────────────────────────
# Global GL-02 OLT client
# Login via POST /sw.cgi dengan base64(user&pass), session via cookie
# ONU data via POST /sw.cgi?get=onuinfo atau get=onuallinfor
# ──────────────────────────────────────────────────────────────────────────────

class GlobalOltClient:
    def __init__(self, host: str, port: int, username: str, password: str, timeout: int = 15):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._base = f"http://{host}:{port}"
        self._jar: http.cookiejar.CookieJar | None = None
        self._opener: urllib.request.OpenerDirector | None = None

    def _get_opener(self) -> urllib.request.OpenerDirector:
        if self._opener is None:
            self._jar = http.cookiejar.CookieJar()
            self._opener = urllib.request.build_opener(
                urllib.request.HTTPCookieProcessor(self._jar)
            )
        return self._opener

    def _post(self, path: str, params: str) -> str:
        opener = self._get_opener()
        payload = params.encode()
        req = urllib.request.Request(
            self._base + path,
            data=payload,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Content-Type": "application/x-www-form-urlencoded",
                "Referer": self._base + "/",
            },
        )
        with opener.open(req, timeout=self.timeout) as r:
            return r.read().decode("utf-8", errors="replace")

    def _login(self) -> bool:
        """Login ke Global OLT. Credential di-encode base64(user&pass)."""
        self._jar = None
        self._opener = None
        sid = base64.b64encode(f"{self.username}&{self.password}".encode()).decode()
        try:
            body = self._post("/sw.cgi", f"set=login&user={sid}")
            # Response XML: <item value="0"/> = sukses, value="1" = gagal
            m = re.search(r'value=["\'](\d+)["\']', body)
            ok = bool(m and m.group(1) == "0")
            if not ok:
                # HTTP 500 biasanya berarti FRP tunnel mode HTTP (bukan TCP).
                # Ubah tunnel ke type=tcp agar /sw.cgi bisa diakses.
                if "500" in body[:50] or "Server Error" in body[:200]:
                    log.error(
                        "Global OLT %s:%d → HTTP 500. "
                        "FRP tunnel kemungkinan mode HTTP, bukan TCP. "
                        "Ganti 'type=tcp' di frpc.ini untuk tunnel ini.",
                        self.host, self.port,
                    )
                else:
                    log.warning("Global OLT login gagal: %s", body[:100])
            return ok
        except Exception as e:
            log.error("Global OLT login error: %s", e)
            return False

    def _fetch_onu_list(self) -> list[ONU]:
        """Fetch semua ONU dari Global GL-02 OLT."""
        if not self._login():
            raise ConnectionError("Global OLT: login gagal")

        onus: list[ONU] = []

        # Coba beberapa endpoint yang umum di GL-02
        for param in ["get=onuallinfor&sysUnit=1", "get=onuinfo&ponId=0&onuId=0&sysUnit=1",
                       "get=onulist&sysUnit=1"]:
            try:
                body = self._post("/sw.cgi", param)
                parsed = self._parse_onu_xml(body)
                if parsed:
                    log.info("Global OLT: %d ONU dari param=%s", len(parsed), param.split("&")[0])
                    return parsed
            except Exception as e:
                log.debug("Global OLT param %s: %s", param, e)

        # Fallback: parse halaman HTML ONU management
        try:
            req = urllib.request.Request(
                self._base + "/m/onu_info.htm",
                headers={"User-Agent": "Mozilla/5.0", "Referer": self._base + "/"},
            )
            with self._get_opener().open(req, timeout=self.timeout) as r:
                html = r.read().decode("utf-8", errors="replace")
            onus = self._parse_onu_html(html)
            log.info("Global OLT: %d ONU dari HTML fallback", len(onus))
        except Exception as e:
            log.warning("Global OLT HTML fallback gagal: %s", e)

        return onus

    def _parse_onu_xml(self, body: str) -> list[ONU]:
        """Parse XML response dari sw.cgi ONU query.

        Format tipikal GL-02:
        <item ponId="0" onuId="1" mac="xx:xx..." status="1" name="..." rxPower="-22.5" .../>
        """
        onus: list[ONU] = []
        # Cari semua item tag dengan ponId/onuId
        for m in re.finditer(
            r'<item\s+([^>]+)/>', body, re.DOTALL
        ):
            attrs = dict(re.findall(r'(\w+)=["\']([^"\']*)["\']', m.group(1)))
            if not attrs.get("ponId") and not attrs.get("mac"):
                continue

            pon_id = attrs.get("ponId", "0")
            onu_id = attrs.get("onuId", "0")
            port = f"0/{int(pon_id)+1}:{int(onu_id)+1}"
            pon_port = f"0/{int(pon_id)+1}"
            mac = attrs.get("mac", "")
            # status: 1=online, 0=offline (varies by firmware)
            status_raw = attrs.get("status", attrs.get("onlineState", "0"))
            status = "Up" if str(status_raw) in ("1", "online", "Online", "Up") else "Down"
            rx = attrs.get("rxPower", attrs.get("rx_power", attrs.get("optRx", "--")))
            name = attrs.get("name", attrs.get("onuName", attrs.get("desc", "")))

            try:
                onu_idx = int(onu_id) + 1
            except ValueError:
                onu_idx = 0

            onus.append(ONU(
                port=port, name=name, mac=mac, status=status,
                rx_power=rx, last_up="", last_down="",
                pon_port=pon_port, onu_index=onu_idx,
            ))

        return onus

    def _parse_onu_html(self, html: str) -> list[ONU]:
        """Fallback: parse tabel HTML ONU dari halaman web."""
        onus: list[ONU] = []
        # Cari baris tabel dengan format MAC address
        mac_pat = re.compile(r'([0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}')
        rows = re.findall(r'<tr[^>]*>(.*?)</tr>', html, re.DOTALL | re.I)
        for row in rows:
            cells = re.findall(r'<td[^>]*>(.*?)</td>', row, re.DOTALL | re.I)
            cells = [re.sub(r'<[^>]+>', '', c).strip() for c in cells]
            if len(cells) < 3:
                continue
            mac_cell = next((c for c in cells if mac_pat.match(c)), None)
            if not mac_cell:
                continue
            status = "Up" if any(s.lower() in ("online", "up", "1") for s in cells) else "Down"
            rx = next((c for c in cells if re.match(r'-?\d+\.?\d*', c) and float(c.replace(",",".")) < 0), "--")
            onus.append(ONU(
                port=f"1/1:{len(onus)+1}", name=cells[0] if cells else "",
                mac=mac_cell, status=status, rx_power=rx,
                last_up="", last_down="", pon_port="1/1", onu_index=len(onus)+1,
            ))
        return onus

    async def fetch_onu_list(self) -> list[ONU]:
        return await asyncio.to_thread(self._fetch_onu_list)

    async def rename_onu(self, pon_port: str, onu_index: int, new_name: str) -> bool:
        return False  # Belum diimplementasi untuk GL-02


# ──────────────────────────────────────────────────────────────────────────────
# C-DATA FD1304E / FD1104S / FD1108S EPON OLT client
# API: POST/GET ke cgi-bin/h.cgi?module=<module_name>
# Login: POST cgi-bin/h.cgi?module=sys_login  {Usrname, Password (MD5 hex)}
# ONU list: GET cgi-bin/h.cgi?module=onu_list_get
# ONU optical: GET cgi-bin/h.cgi?module=ont_optical_list_get
# ──────────────────────────────────────────────────────────────────────────────

class CdataOltClient:
    """Client untuk C-DATA EPON OLT (FD1104S, FD1108S, FD1304E, dll).

    API berbasis CGI: cgi-bin/h.cgi?module=<modul>
    Password di-hash MD5 sebelum dikirim (sesuai frontend Vue.js OLT).
    """

    _CGI = "cgi-bin/h.cgi"

    def __init__(self, host: str, port: int, username: str, password: str, timeout: int = 15):
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.timeout = timeout
        self._base = f"http://{host}:{port}"
        self._token: str = ""

    def _cgi_post(self, module: str, data: dict) -> dict:
        """POST ke cgi-bin/h.cgi?module=<module>. Return parsed JSON dict."""
        import json
        payload = json.dumps(data).encode()
        url = f"{self._base}/{self._CGI}?module={module}"
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
            "Referer": self._base + "/",
        }
        if self._token:
            headers["token"] = self._token
        req = urllib.request.Request(url, data=payload, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            body = r.read().decode("utf-8", errors="replace")
        return json.loads(body)

    def _cgi_get(self, module: str, params: dict | None = None) -> dict:
        """GET cgi-bin/h.cgi?module=<module>[&params]. Return parsed JSON dict."""
        import json
        qs = f"module={module}"
        if params:
            qs += "&" + urllib.parse.urlencode(params)
        url = f"{self._base}/{self._CGI}?{qs}"
        headers = {"User-Agent": "Mozilla/5.0", "Referer": self._base + "/"}
        if self._token:
            headers["token"] = self._token
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            body = r.read().decode("utf-8", errors="replace")
        return json.loads(body)

    def _md5(self, text: str) -> str:
        import hashlib
        return hashlib.md5(text.encode()).hexdigest()

    def _login(self) -> bool:
        """Login ke C-DATA OLT. Password di-hash MD5, simpan token dari response."""
        self._token = ""
        try:
            resp = self._cgi_post("sys_login", {
                "Usrname": self.username,
                "Password": self._md5(self.password),
            })
            # Response: {"code": 0, "description": "success.", "data": {"token": "xxx", ...}}
            code = resp.get("code", resp.get("result", resp.get("errCode", -1)))
            if code == 0:
                self._token = resp.get("data", {}).get("token", "")
                log.info("C-DATA login OK: %s:%d token=%s", self.host, self.port, self._token[:8])
                return True
            log.warning("C-DATA login gagal code=%s: %s", code, resp.get("description", ""))
            return False
        except Exception as e:
            log.warning("C-DATA login error %s:%d → %s", self.host, self.port, e)
            return False

    def _cgi_get_paged(self, module: str, page_size: int = 32) -> list[dict]:
        """Fetch semua halaman dari module yang support pagination PageNumber/PageSize."""
        all_rows: list[dict] = []
        page = 1
        while True:
            resp = self._cgi_get(module, {"PageNumber": page, "PageSize": page_size})
            if resp.get("code") != 0:
                log.warning("C-DATA %s page=%d code=%s", module, page, resp.get("code"))
                break
            data = resp.get("data", {})
            items = data.get("list", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
            all_rows.extend(items)
            total = data.get("PageTotal", 0) if isinstance(data, dict) else 0
            if not items or len(all_rows) >= total:
                break
            page += 1
        return all_rows

    def _fetch_onu_list(self) -> list[ONU]:
        """Fetch daftar semua ONU via module onu_list_get (dengan pagination)."""
        if not self._login():
            raise ConnectionError(f"C-DATA OLT {self.host}: login gagal")

        try:
            rows = self._cgi_get_paged("onu_list_get", page_size=32)
        except Exception as e:
            log.warning("C-DATA onu_list_get gagal: %s", e)
            rows = []

        # Fetch optical info (RX power) per halaman juga
        optical_map: dict[str, str] = {}
        try:
            opt_rows = self._cgi_get_paged("ont_optical_list_get", page_size=32)
            for item in opt_rows:
                # PonId format: "0/1/1" → port=0/1, onuId=1
                pon_id  = item.get("PonId", "")
                onu_idx = item.get("OnuId", 0)
                rx      = item.get("RxPower", item.get("rxPower", "--"))
                key     = f"{pon_id}:{onu_idx}"
                optical_map[key] = str(rx) if rx else "--"
        except Exception:
            pass

        onus: list[ONU] = []
        for row in rows:
            try:
                # C-DATA FD1304E field names (CamelCase)
                # PonId: "0/1/1" = "slot/pon/... " actually "0/1" = pon port, "0/1/1" = pon port + onu
                pon_id   = str(row.get("PonId", "0/1"))   # e.g. "0/1/1"
                onu_id   = int(row.get("OnuId", 0))
                name     = str(row.get("OnuName", row.get("OnuDesc", "")))
                mac      = str(row.get("Mac", "")).upper()
                # RunningState: 1=online, 0=offline
                run_st   = row.get("RunningState", 0)
                status   = "Up" if int(run_st) == 1 else "Down"
                last_up  = str(row.get("LastUpTime", ""))
                last_dn  = str(row.get("LastDownTime", ""))

                # PonId "0/1/1" → pon_port "epon0/1", port "epon0/1:1"
                # Pisahkan: "0/1" untuk pon, onu_id dari OnuId
                pon_part = "/".join(pon_id.split("/")[:2]) if "/" in pon_id else pon_id
                pon_port = f"epon{pon_part}"
                port_str = f"epon{pon_part}:{onu_id}"

                opt_key  = f"{pon_id}:{onu_id}"
                rx       = optical_map.get(opt_key, "--")

                onus.append(ONU(
                    port=port_str, name=name, mac=mac,
                    status=status, rx_power=rx,
                    last_up=last_up, last_down=last_dn,
                    pon_port=pon_port, onu_index=onu_id,
                ))
            except Exception as e:
                log.debug("C-DATA parse ONU row gagal: %s | row=%s", e, row)

        log.info("C-DATA: %d ONU berhasil di-fetch dari %s", len(onus), self.host)
        return onus

    async def fetch_onu_list(self) -> list[ONU]:
        return await asyncio.to_thread(self._fetch_onu_list)

    def _pon_id_from_port(self, pon_port: str, onu_index: int) -> str:
        """Konversi pon_port 'epon0/1' + onu_index → PonId '0/1/1' untuk C-DATA API."""
        raw = pon_port.replace("epon", "").strip()   # "0/1"
        return f"{raw}/{onu_index}"                   # "0/1/1"

    async def rename_onu(self, pon_port: str, onu_index: int, new_name: str) -> bool:
        """Set deskripsi ONU via onu_desc_set. pon_port: 'epon0/1', onu_index: int."""
        def _do():
            if not self._login():
                return False
            try:
                pon_id = self._pon_id_from_port(pon_port, onu_index)
                resp = self._cgi_post("onu_desc_set", {
                    "PonId": pon_id,
                    "OnuId": onu_index,
                    "OnuDesc": new_name[:64],
                })
                ok = resp.get("code", -1) == 0
                if ok:
                    log.info("C-DATA rename ONU %s → '%s' OK", pon_id, new_name)
                else:
                    log.warning("C-DATA rename ONU %s gagal: %s", pon_id, resp)
                return ok
            except Exception as e:
                log.warning("C-DATA rename ONU gagal: %s", e)
                return False
        return await asyncio.to_thread(_do)


def create_olt_client(host: str, port: int, username: str, password: str,
                      timeout: int = 15, olt_type: str = "hioso") -> "OltClient | GlobalOltClient | CdataOltClient":
    """Factory: buat OLT client berdasarkan tipe."""
    if olt_type == "cdata":
        return CdataOltClient(host, port, username, password, timeout)
    if olt_type == "global":
        return GlobalOltClient(host, port, username, password, timeout)
    return OltClient(host, port, username, password, timeout)
