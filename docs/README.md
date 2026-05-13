# Mikrotik PPPoE Monitor Bot

Bot Telegram untuk monitoring pelanggan PPPoE pada Mikrotik RouterOS (v6 & v7).
Mendukung **multi-instance** — satu codebase, beberapa config untuk beberapa Mikrotik / grup Telegram.

## Fitur

- 💬 Command interaktif di grup Telegram:
  - `/cek <nama>` — cek status pelanggan (by username PPPoE atau substring nama di comment)
  - `/online` — list PPPoE yang sedang online
  - `/offline` — list PPPoE yang sedang offline
  - `/help` — daftar command
- 🔔 Notifikasi otomatis ke grup saat PPPoE **DOWN** / **UP**
- ⏱️ Polling interval konfigurabel (default 30 detik)
- 🛡️ Grace period untuk hindari flap notification

## Persyaratan

- Linux server dengan Python 3.10+
- Akses ke Mikrotik via API (port 8728 / 8729 SSL) — biasanya via VPN
- User Mikrotik dengan permission **read** (cukup untuk monitoring)
- Bot token Telegram (buat via [@BotFather](https://t.me/BotFather))
- Bot sudah ditambahkan ke grup teknisi sebagai admin (supaya bisa kirim pesan)

## Setup

### 1. Clone & install

```bash
sudo mkdir -p /opt/mikrotik-monitor-bot
sudo chown -R $USER:$USER /opt/mikrotik-monitor-bot

# Copy source code ke /opt/mikrotik-monitor-bot
cp -r ~/projects/mikrotik-monitor-bot/* /opt/mikrotik-monitor-bot/
cd /opt/mikrotik-monitor-bot

# Virtual env
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

### 2. Bikin user system (untuk systemd)

```bash
sudo useradd -r -s /usr/sbin/nologin mikrotikbot
sudo mkdir -p /var/lib/mikrotik-bot /var/log/mikrotik-bot
sudo chown mikrotikbot:mikrotikbot /var/lib/mikrotik-bot /var/log/mikrotik-bot
sudo chown -R mikrotikbot:mikrotikbot /opt/mikrotik-monitor-bot
```

### 3. Konfigurasi per sektor

Copy contoh config menjadi satu file per sektor:

```bash
cp configs/config.yaml.example configs/sektor-a.yaml
cp configs/config.yaml.example configs/sektor-b.yaml
```

Edit kedua file dengan nilai sesuai:
- `mikrotik.host` — IP Mikrotik (via VPN)
- `mikrotik.username` / `password` — kredensial read-only
- `telegram.bot_token` — token bot
- `telegram.group_chat_id` — chat ID grup (negatif untuk supergroup)
- `storage.db_path` — beda untuk tiap instance: `/var/lib/mikrotik-bot/sektor-a.db`, dst.
- `logging.file` — beda untuk tiap instance: `/var/log/mikrotik-bot/sektor-a.log`, dst.

### 4. Setup user Mikrotik (read-only)

Di terminal Mikrotik:

```
/user group add name=monitor policy=read,api,!ftp,!local,!ssh,!telnet,!winbox,!web,!password,!policy,!reboot,!test,!write,!sniff,!sensitive,!romon
/user add name=monitorbot password=PASSWORD-KUAT group=monitor
```

### 5. Dapatkan chat_id grup

1. Tambahkan bot ke grup, jadikan admin
2. Kirim pesan apa saja di grup
3. Buka di browser:
   ```
   https://api.telegram.org/bot<BOT_TOKEN>/getUpdates
   ```
4. Cari `"chat":{"id": -100...}` — itu chat_id-nya

### 6. Test manual sekali

```bash
sudo -u mikrotikbot /opt/mikrotik-monitor-bot/.venv/bin/python \
    -m src.main /opt/mikrotik-monitor-bot/configs/sektor-a.yaml
```

Cek log untuk error. Kirim `/help` di grup Telegram — bot harus respon.

### 7. Pasang systemd service

```bash
sudo cp systemd/mikrotik-bot@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now mikrotik-bot@sektor-a.service
sudo systemctl enable --now mikrotik-bot@sektor-b.service
```

Service template `mikrotik-bot@.service` otomatis baca config dari `configs/<nama-instance>.yaml`.

### 8. Cek status

```bash
sudo systemctl status mikrotik-bot@sektor-a
sudo journalctl -u mikrotik-bot@sektor-a -f
```

## Troubleshooting

| Masalah | Solusi |
|---|---|
| `Connection refused` ke Mikrotik | Cek API service aktif: `/ip service print`, enable `api` port 8728 |
| `invalid user or password` | Cek user/password Mikrotik, dan permission group `read+api` |
| Bot tidak respon di grup | Cek `group_chat_id` di config — harus persis sama dengan grup yang dipakai |
| Notifikasi tidak kirim | Bot harus admin di grup, atau setidaknya member yang boleh kirim pesan |
| `/cek nama` tidak ketemu | Pastikan nama pelanggan ada di field `comment` PPP secret |

## Arsitektur

```
mikrotik-monitor-bot/
├── src/
│   ├── main.py        # Entry point
│   ├── config.py      # Loader YAML config
│   ├── mikrotik.py    # Wrapper librouteros (v6 & v7)
│   ├── bot.py         # Aiogram dispatcher + command handlers
│   ├── monitor.py     # Background poller untuk deteksi up/down
│   ├── storage.py     # SQLite state storage
│   └── formatter.py   # Format pesan Telegram
├── configs/
│   └── *.yaml         # Satu file per instance
├── systemd/
│   └── mikrotik-bot@.service  # Service template multi-instance
└── docs/
    └── README.md
```
