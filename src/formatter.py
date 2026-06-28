"""Helper untuk format pesan Telegram (HTML mode)."""
from __future__ import annotations

import html
from datetime import datetime

from .customers import Customer
from .mikrotik import PppActive, PppSecret


def _esc(s: str | None) -> str:
    return html.escape(s) if s else ""


def _customer_short(c: Customer | None) -> str:
    """Satu baris ringkasan pelanggan."""
    if not c:
        return "<i>(tidak ada di database pelanggan)</i>"
    parts = [f"<b>{_esc(c.name)}</b>"]
    if c.status and c.status.upper() != "AKTIF":
        parts.append(f"[{_esc(c.status)}]")
    return " ".join(parts)


def _customer_block(c: Customer | None) -> str:
    """Block multi-baris detail pelanggan."""
    if not c:
        return "Pelanggan: <i>(tidak ada di database)</i>"
    lines = [f"Nama: <b>{_esc(c.name)}</b>"]
    if c.phone:
        lines.append(f"📞 Telepon: <code>{_esc(c.phone)}</code>")
    if c.alamat or c.desa:
        addr_parts = [c.alamat, c.desa, c.kecamatan]
        addr = ", ".join(p for p in addr_parts if p)
        lines.append(f"🏠 Alamat: {_esc(addr)}")
    if c.odp:
        lines.append(f"🔌 ODP: <code>{_esc(c.odp)}</code>")
    if c.paket:
        lines.append(f"📦 Paket: {_esc(c.paket)}")
    if c.status:
        lines.append(f"💳 Status: {_esc(c.status)}")
    return "\n".join(lines)


def _clean_port(port: str) -> str:
    """Strip server prefix dari port key: 'RB SERVER X:0/1:1' → '0/1:1'."""
    slash = port.find("/")
    if slash > 0:
        colon = port.rfind(":", 0, slash)
        if colon >= 0:
            return port[colon + 1:]
    return port


def fmt_user_status(secret: PppSecret, active: PppActive | None, customer: Customer | None, onu_info: dict | None = None) -> str:
    """Output untuk /cek — ringkas tapi informatif."""
    if active is None:
        if secret.disabled:
            conn_status = "🚫 <b>DISABLED</b>"
        else:
            conn_status = "🔴 <b>OFFLINE</b>"
        conn_info = ""
    else:
        conn_status = "🟢 <b>ONLINE</b>"
        conn_info = (
            f"\nIP: <code>{_esc(active.address)}</code>"
            f"\nMAC: <code>{_esc(active.caller_id)}</code>"
            f"\nUptime: <code>{_esc(active.uptime)}</code>"
        )

    customer_line = (
        f"\n{_customer_block(customer)}\n" if customer
        else "\n<i>(belum ada di database pelanggan)</i>\n"
    )

    return (
        f"PPPoE: <code>{_esc(secret.name)}</code>\n"
        f"{customer_line}"
        f"Profile: <code>{_esc(secret.profile)}</code>\n"
        f"Status: {conn_status}"
        f"{conn_info}"
        f"{_onu_block(onu_info, for_up_alert=(active is not None), show_diagnosis=(active is None))}"
    )


def fmt_user_info(secret: PppSecret, active: PppActive | None, customer: Customer | None, onu_info: dict | None = None) -> str:
    """Output untuk /info — detail lengkap."""
    if customer is None:
        return fmt_user_status(secret, active, None, onu_info)

    if active is None:
        conn = "🚫 DISABLED" if secret.disabled else "🔴 OFFLINE"
        conn_info = ""
    else:
        conn = "🟢 ONLINE"
        conn_info = (
            f"\nIP: <code>{_esc(active.address)}</code>"
            f"\nMAC: <code>{_esc(active.caller_id)}</code>"
            f"\nUptime: <code>{_esc(active.uptime)}</code>"
        )

    lines = [
        f"<b>Detail Pelanggan</b>",
        f"",
        f"PPPoE: <code>{_esc(secret.name)}</code>",
        f"Nama: <b>{_esc(customer.name)}</b>",
    ]
    if customer.phone:
        lines.append(f"📞 Telepon: <code>{_esc(customer.phone)}</code>")
    if customer.alamat or customer.desa or customer.kecamatan or customer.kota:
        addr = ", ".join(p for p in [customer.alamat, customer.desa, customer.kecamatan, customer.kota] if p)
        lines.append(f"🏠 Alamat: {_esc(addr)}")
    if customer.odp:
        lines.append(f"🔌 ODP: <code>{_esc(customer.odp)}</code>")
    if customer.area:
        lines.append(f"📍 Area: {_esc(customer.area)}")
    if customer.paket:
        lines.append(f"📦 Paket: {_esc(customer.paket)}")
    if customer.status:
        lines.append(f"💳 Status billing: {_esc(customer.status)}")
    if customer.jatuh_tempo:
        lines.append(f"📅 Jatuh tempo: {_esc(customer.jatuh_tempo)}")
    lines.append("")
    lines.append(f"Profile: <code>{_esc(secret.profile)}</code>")
    lines.append(f"Koneksi: {conn}{conn_info}")
    if onu_info:
        lines.append(_onu_block(onu_info, for_up_alert=(active is not None), show_diagnosis=(active is None)).lstrip("\n"))
    return "\n".join(lines)


def _onu_block(onu_info: dict | None, for_up_alert: bool = False, show_diagnosis: bool = True) -> str:
    """Block info ONU lengkap untuk alert PPPoE (down/up) dan /cek."""
    if not onu_info:
        return ""
    is_up = bool(onu_info.get("is_up"))
    port = _clean_port(onu_info.get("port", ""))
    rx = onu_info.get("rx_power", "--")
    onu_name = onu_info.get("onu_name", "")
    name_part = f" ({_esc(onu_name)})" if onu_name and onu_name.upper() != "NA" else ""

    if is_up:
        rx_warn = ""
        try:
            rx_val = float(rx)
            if rx_val < -27:
                rx_warn = " ⚠️ sinyal lemah!"
            elif rx_val < -24:
                rx_warn = " (sinyal cukup)"
        except (ValueError, TypeError):
            pass
        diagnosis = ""
        if show_diagnosis and not for_up_alert:
            diagnosis = "\n💡 Penyebab: masalah PPPoE/autentikasi/router"
        return (
            f"\n─────────────────\n"
            f"🔌 ONU: <code>{_esc(port)}</code>{name_part}\n"
            f"Status: 🟢 Online\n"
            f"Redaman: <code>{_esc(rx)} dBm</code>{rx_warn}"
            f"{diagnosis}"
        )
    else:
        diagnosis = "\n⚠️ Penyebab: gangguan fiber/kabel/ONT" if show_diagnosis else ""
        return (
            f"\n─────────────────\n"
            f"🔌 ONU: <code>{_esc(port)}</code>{name_part}\n"
            f"Status: 🔴 <b>OFFLINE</b>\n"
            f"Redaman: <code>--</code> (tidak ada sinyal)"
            f"{diagnosis}"
        )


def fmt_down_alert(
    secret: PppSecret,
    last_ip: str | None,
    down_since: int,
    customer: Customer | None,
    server_name: str = "",
    onu_info: dict | None = None,
) -> str:
    ts = datetime.fromtimestamp(down_since).strftime("%d/%m/%Y %H:%M:%S")
    customer_summary = _customer_short(customer)
    extras = []
    if server_name:
        extras.append(f"📡 <b>{_esc(server_name)}</b>")
    if customer:
        if customer.phone:
            extras.append(f"📞 <code>{_esc(customer.phone)}</code>")
        if customer.odp:
            extras.append(f"ODP: <code>{_esc(customer.odp)}</code>")
        if customer.alamat or customer.desa:
            addr = ", ".join(p for p in [customer.alamat, customer.desa] if p)
            extras.append(f"🏠 {_esc(addr)}")
    extra_block = ("\n" + " | ".join(extras)) if extras else ""
    onu_block = _onu_block(onu_info)

    return (
        f"🔴 <b>PPPoE DOWN</b>\n"
        f"User: <code>{_esc(secret.name)}</code>\n"
        f"Pelanggan: {customer_summary}"
        f"{extra_block}"
        f"{onu_block}\n"
        f"─────────────────\n"
        f"IP terakhir: <code>{_esc(last_ip or '-')}</code>\n"
        f"Sejak: <code>{ts}</code>"
    )


def fmt_up_alert(
    secret: PppSecret,
    active: PppActive,
    customer: Customer | None,
    server_name: str = "",
    onu_info: dict | None = None,
) -> str:
    customer_summary = _customer_short(customer)
    extras = []
    if server_name:
        extras.append(f"📡 <b>{_esc(server_name)}</b>")
    if customer:
        if customer.phone:
            extras.append(f"📞 <code>{_esc(customer.phone)}</code>")
        if customer.odp:
            extras.append(f"ODP: <code>{_esc(customer.odp)}</code>")
        if customer.alamat or customer.desa:
            addr = ", ".join(p for p in [customer.alamat, customer.desa] if p)
            extras.append(f"🏠 {_esc(addr)}")
    extra_block = ("\n" + " | ".join(extras)) if extras else ""
    onu_block = _onu_block(onu_info, for_up_alert=True)

    return (
        f"🟢 <b>PPPoE UP</b>\n"
        f"User: <code>{_esc(secret.name)}</code>\n"
        f"Pelanggan: {customer_summary}"
        f"{extra_block}"
        f"{onu_block}\n"
        f"─────────────────\n"
        f"IP: <code>{_esc(active.address)}</code>\n"
        f"MAC: <code>{_esc(active.caller_id)}</code>\n"
        f"Uptime: <code>{_esc(active.uptime)}</code>"
    )


def fmt_list(actives: list[PppActive], offline_count: int) -> str:
    lines = [f"🟢 <b>Online: {len(actives)}</b> | 🔴 Offline: {offline_count}", ""]
    shown = actives[:50]
    for a in shown:
        lines.append(f"• <code>{_esc(a.name)}</code> — {_esc(a.address)}")
    if len(actives) > 50:
        lines.append(f"<i>... dan {len(actives) - 50} user lainnya</i>")
    return "\n".join(lines)


def fmt_offline_list(secrets: list[PppSecret], directory) -> str:
    enabled = [s for s in secrets if not s.disabled]
    lines = [f"🔴 <b>Offline: {len(enabled)}</b>", ""]
    shown = enabled[:50]
    for s in shown:
        c = directory.get(s.name) if directory else None
        label = c.name if c else "-"
        lines.append(f"• <code>{_esc(s.name)}</code> — {_esc(label)}")
    if len(enabled) > 50:
        lines.append(f"<i>... dan {len(enabled) - 50} user lainnya</i>")
    return "\n".join(lines)


def fmt_iface_down(iface_name: str, instance_name: str) -> str:
    return (
        f"⚠️ <b>INTERFACE DOWN</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Interface: <code>{_esc(iface_name)}</code>"
    )


def fmt_iface_up(iface_name: str, instance_name: str) -> str:
    return (
        f"✅ <b>INTERFACE UP</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Interface: <code>{_esc(iface_name)}</code>"
    )


def fmt_internet_down(instance_name: str, gateway: str) -> str:
    return (
        f"🌐 <b>INTERNET DOWN</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Default gateway: <code>{_esc(gateway)}</code>\n"
        f"<i>Default route inactive — gateway tidak respon ping</i>"
    )


def fmt_internet_up(instance_name: str, gateway: str) -> str:
    return (
        f"🌐 <b>INTERNET UP</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Default gateway: <code>{_esc(gateway)}</code>"
    )


def fmt_mass_down_alert(offline_count: int, total: int, instance_name: str, threshold: int) -> str:
    return (
        f"🚨 <b>GANGGUAN MASSAL</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Offline: <b>{offline_count}</b> dari {total} pelanggan\n"
        f"<i>Threshold alert: {threshold}+ offline sekaligus</i>"
    )


def fmt_mass_down_recovery(offline_count: int, total: int, instance_name: str) -> str:
    return (
        f"✅ <b>JARINGAN NORMAL KEMBALI</b>\n"
        f"Mikrotik: <b>{_esc(instance_name)}</b>\n"
        f"Offline sekarang: <b>{offline_count}</b> dari {total} pelanggan"
    )


def fmt_daily_report(
    instance_name: str,
    stats: dict,
    down_events_24h: int,
    top_users: list[dict],
    report_date: str,
    onu_stats: dict | None = None,
) -> str:
    total = stats.get("total") or 0
    online = stats.get("online") or 0
    offline = stats.get("offline") or 0
    uptime_pct = round(online / total * 100, 1) if total > 0 else 0
    lines = [
        f"📊 <b>Laporan Harian</b>",
        f"Mikrotik: <b>{_esc(instance_name)}</b>",
        f"Tanggal: {_esc(report_date)}",
        f"",
        f"🟢 Online: <b>{online}</b>",
        f"🔴 Offline: <b>{offline}</b>",
        f"📡 Total terpantau: <b>{total}</b>",
        f"⏱ Uptime saat ini: <b>{uptime_pct}%</b>",
        f"",
        f"📉 Disconnect 24 jam terakhir: <b>{down_events_24h}x</b>",
    ]
    if top_users:
        lines.append("")
        lines.append("🔁 Paling sering disconnect:")
        for u in top_users:
            lines.append(f"  • <code>{_esc(u['name'])}</code> — {u['cnt']}x")
    if onu_stats:
        onu_total = onu_stats.get("total") or 0
        onu_up = onu_stats.get("up") or 0
        onu_down = onu_stats.get("down") or 0
        lines.append("")
        lines.append(f"🔌 <b>ONU/ONT (OLT)</b>")
        lines.append(f"  🟢 Up: <b>{onu_up}</b> | 🔴 Down: <b>{onu_down}</b> | Total: {onu_total}")
    return "\n".join(lines)


def fmt_onu_down(onu_port: str, onu_name: str, mac: str, rx_power: str, instance_name: str) -> str:
    label = onu_name if onu_name and onu_name.upper() != "NA" else mac
    return (
        f"🔴 <b>ONU DOWN</b>\n"
        f"OLT: <b>{_esc(instance_name)}</b>\n"
        f"Port: <code>{_esc(onu_port)}</code>\n"
        f"ONU: <code>{_esc(label)}</code>\n"
        f"MAC: <code>{_esc(mac)}</code>\n"
        f"RxPower: <code>{_esc(rx_power)} dBm</code>"
    )


def fmt_onu_up(onu_port: str, onu_name: str, mac: str, rx_power: str, instance_name: str) -> str:
    label = onu_name if onu_name and onu_name.upper() != "NA" else mac
    return (
        f"🟢 <b>ONU UP</b>\n"
        f"OLT: <b>{_esc(instance_name)}</b>\n"
        f"Port: <code>{_esc(onu_port)}</code>\n"
        f"ONU: <code>{_esc(label)}</code>\n"
        f"MAC: <code>{_esc(mac)}</code>\n"
        f"RxPower: <code>{_esc(rx_power)} dBm</code>"
    )


def fmt_onu_summary(onus: list, mac_to_pppoe: dict[str, str]) -> str:
    """Ringkasan ONU: header + daftar yang DOWN saja."""
    if not onus:
        return "📡 Tidak ada ONU terdaftar di OLT"
    up = [o for o in onus if o.is_up]
    down = [o for o in onus if not o.is_up]
    lines = [f"📡 <b>ONU Status</b> — 🟢 {len(up)} UP | 🔴 {len(down)} DOWN | Total {len(onus)}", ""]

    if down:
        lines.append("🔴 <b>ONU Offline:</b>")
        for o in sorted(down, key=lambda x: x.port):
            label = o.name if o.name and o.name.upper() != "NA" else o.mac
            pppoe_user = mac_to_pppoe.get(o.mac_normalized, "")
            pppoe_part = f" → <code>{_esc(pppoe_user)}</code>" if pppoe_user else ""
            lines.append(f"  🔴 <code>{_esc(o.port)}</code> {_esc(label)}{pppoe_part}")
    else:
        lines.append("✅ Semua ONU online")

    lines.append("")
    lines.append("<i>Gunakan /onu all untuk daftar lengkap</i>")
    return "\n".join(lines)


def fmt_onu_list_chunks(onus: list, mac_to_pppoe: dict[str, str]) -> list[str]:
    """Split daftar ONU per PON port, return list pesan (max ~3500 char each)."""
    if not onus:
        return ["📡 Tidak ada ONU terdaftar di OLT"]

    # Kelompokkan per PON port
    from collections import defaultdict
    groups: dict[str, list] = defaultdict(list)
    for o in sorted(onus, key=lambda x: x.port):
        groups[o.pon_port].append(o)

    up_total = sum(1 for o in onus if o.is_up)
    down_total = len(onus) - up_total

    messages = []
    header = f"📡 <b>ONU List</b> — 🟢 {up_total} UP | 🔴 {down_total} DOWN | Total {len(onus)}"
    current_lines = [header, ""]
    current_len = len(header) + 2

    for pon_port, group in sorted(groups.items()):
        section_lines = [f"<b>PON {_esc(pon_port)}</b>"]
        for o in group:
            icon = "🟢" if o.is_up else "🔴"
            label = o.name if o.name and o.name.upper() != "NA" else "<i>NA</i>"
            pppoe_user = mac_to_pppoe.get(o.mac_normalized, "")
            pppoe_part = f" → <code>{_esc(pppoe_user)}</code>" if pppoe_user else ""
            rx = f" [{_esc(o.rx_power)}dBm]" if o.rx_power and o.rx_power not in ("--", "") else ""
            section_lines.append(f"{icon} <code>{_esc(o.port)}</code> {label}{pppoe_part}{rx}")
        section_lines.append("")

        section_text = "\n".join(section_lines)
        if current_len + len(section_text) > 3500 and len(current_lines) > 2:
            messages.append("\n".join(current_lines))
            current_lines = [header, ""]
            current_len = len(header) + 2

        current_lines.extend(section_lines)
        current_len += len(section_text)

    if current_lines:
        messages.append("\n".join(current_lines))
    return messages


def fmt_sinkron_result(matched: list[tuple[str, str, str]], no_match: list) -> str:
    """Format hasil sinkronisasi ONU ↔ PPPoE MAC."""
    lines = ["🔄 <b>Sinkronisasi ONU ↔ PPPoE</b>", ""]
    if matched:
        lines.append(f"✅ <b>Berhasil link {len(matched)} ONU:</b>")
        for port, pppoe_user, server_name in matched:
            lines.append(f"  <code>{_esc(port)}</code> → <b>{_esc(pppoe_user)}</b> [{_esc(server_name)}]")
    else:
        lines.append("ℹ️ Tidak ada ONU yang cocok dengan PPPoE aktif")
    if no_match:
        lines.append("")
        lines.append(f"❓ <b>{len(no_match)} ONU tanpa match PPPoE:</b>")
        for port, mac in no_match[:10]:
            lines.append(f"  <code>{_esc(port)}</code> — <code>{_esc(mac)}</code>")
        if len(no_match) > 10:
            lines.append(f"  <i>... dan {len(no_match) - 10} lainnya</i>")
    return "\n".join(lines)


def fmt_search_results(customers: list[Customer]) -> str:
    if not customers:
        return "❓ Tidak ada pelanggan yang cocok"
    lines = [f"🔍 Hasil pencarian: <b>{len(customers)}</b>", ""]
    for c in customers[:20]:
        lines.append(f"• <code>{_esc(c.username)}</code> — {_esc(c.name)}")
    if len(customers) > 20:
        lines.append(f"<i>... dan {len(customers) - 20} lagi</i>")
    return "\n".join(lines)
