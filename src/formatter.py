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


def fmt_user_status(secret: PppSecret, active: PppActive | None, customer: Customer | None) -> str:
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
    )


def fmt_user_info(secret: PppSecret, active: PppActive | None, customer: Customer | None) -> str:
    """Output untuk /info — detail lengkap."""
    if customer is None:
        return fmt_user_status(secret, active, None)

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
    return "\n".join(lines)


def fmt_down_alert(
    secret: PppSecret,
    last_ip: str | None,
    down_since: int,
    customer: Customer | None,
    server_name: str = "",
) -> str:
    ts = datetime.fromtimestamp(down_since).strftime("%Y-%m-%d %H:%M:%S")
    customer_summary = _customer_short(customer)
    extras = []
    if server_name:
        extras.append(f"📡 Server: <b>{_esc(server_name)}</b>")
    if customer:
        if customer.phone:
            extras.append(f"📞 <code>{_esc(customer.phone)}</code>")
        if customer.odp:
            extras.append(f"🔌 ODP <code>{_esc(customer.odp)}</code>")
        if customer.alamat or customer.desa:
            addr = ", ".join(p for p in [customer.alamat, customer.desa] if p)
            extras.append(f"🏠 {_esc(addr)}")
    extra_block = ("\n" + "\n".join(extras)) if extras else ""

    return (
        f"🔴 <b>PPPoE DOWN</b>\n"
        f"User: <code>{_esc(secret.name)}</code>\n"
        f"Pelanggan: {customer_summary}"
        f"{extra_block}\n"
        f"IP terakhir: <code>{_esc(last_ip or '-')}</code>\n"
        f"Sejak: <code>{ts}</code>"
    )


def fmt_up_alert(
    secret: PppSecret,
    active: PppActive,
    customer: Customer | None,
    server_name: str = "",
) -> str:
    customer_summary = _customer_short(customer)
    server_line = f"\n📡 Server: <b>{_esc(server_name)}</b>" if server_name else ""
    return (
        f"🟢 <b>PPPoE UP</b>\n"
        f"User: <code>{_esc(secret.name)}</code>\n"
        f"Pelanggan: {customer_summary}"
        f"{server_line}\n"
        f"IP: <code>{_esc(active.address)}</code>"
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
