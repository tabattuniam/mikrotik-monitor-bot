from dataclasses import dataclass
from pathlib import Path
import yaml


@dataclass
class ServerConfig:
    name: str
    host: str
    port: int
    username: str
    password: str
    use_tls: bool
    timeout: int


# Backward compat
MikrotikConfig = ServerConfig


@dataclass
class TelegramConfig:
    bot_token: str
    group_chat_id: int


@dataclass
class MonitorConfig:
    poll_interval_seconds: int
    notify_on_down: bool
    notify_on_up: bool
    down_grace_seconds: int
    mass_down_threshold: int = 5
    daily_report_hour: int = 7


@dataclass
class StorageConfig:
    db_path: str


@dataclass
class LoggingConfig:
    level: str
    file: str | None


@dataclass
class CustomersConfig:
    enabled: bool
    source_url: str
    refresh_seconds: int


@dataclass
class HealthConfig:
    enabled: bool
    notify_interface: bool
    notify_internet: bool
    interface_types: list[str]


@dataclass
class OltConfig:
    enabled: bool
    host: str
    port: int
    username: str
    password: str
    timeout: int = 15
    notify_on_down: bool = True
    notify_on_up: bool = True
    down_grace_seconds: int = 120
    auto_rename: bool = False  # rename ONU secara otomatis saat PPPoE match ditemukan
    olt_type: str = "hioso"   # hioso | global | cdata


@dataclass
class AppConfig:
    instance_name: str
    servers: list[ServerConfig]
    telegram: TelegramConfig
    monitor: MonitorConfig
    storage: StorageConfig
    logging: LoggingConfig
    customers: CustomersConfig
    health: HealthConfig
    olt: OltConfig | None = None


def load_config(path: str | Path) -> AppConfig:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    # Support both new 'servers' format and old 'mikrotik' format
    if "servers" in raw:
        servers = [ServerConfig(**s) for s in raw["servers"]]
    elif "mikrotik" in raw:
        servers = [ServerConfig(name=raw["instance_name"], **raw["mikrotik"])]
    else:
        raise ValueError("Config harus punya key 'servers' atau 'mikrotik'")

    customers_raw = raw.get("customers", {"enabled": False, "source_url": "", "refresh_seconds": 21600})
    health_raw = raw.get(
        "health",
        {"enabled": True, "notify_interface": True, "notify_internet": True, "interface_types": ["ether", "sfp"]},
    )
    olt_cfg = None
    if "olt" in raw and raw["olt"].get("enabled", False):
        olt_raw = raw["olt"]
        olt_cfg = OltConfig(
            enabled=olt_raw.get("enabled", False),
            host=olt_raw["host"],
            port=olt_raw.get("port", 3542),
            username=olt_raw.get("username", "admin"),
            password=olt_raw.get("password", "admin"),
            timeout=olt_raw.get("timeout", 15),
            notify_on_down=olt_raw.get("notify_on_down", True),
            notify_on_up=olt_raw.get("notify_on_up", True),
            down_grace_seconds=olt_raw.get("down_grace_seconds", 120),
            auto_rename=olt_raw.get("auto_rename", False),
            olt_type=olt_raw.get("olt_type", "hioso"),
        )
    return AppConfig(
        instance_name=raw["instance_name"],
        servers=servers,
        telegram=TelegramConfig(**raw["telegram"]),
        monitor=MonitorConfig(**raw["monitor"]),
        storage=StorageConfig(**raw["storage"]),
        logging=LoggingConfig(**raw.get("logging", {"level": "INFO", "file": None})),
        customers=CustomersConfig(**customers_raw),
        health=HealthConfig(**health_raw),
        olt=olt_cfg,
    )
