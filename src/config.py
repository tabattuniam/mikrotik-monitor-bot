from dataclasses import dataclass
from pathlib import Path
import yaml


@dataclass
class MikrotikConfig:
    host: str
    port: int
    username: str
    password: str
    use_tls: bool
    timeout: int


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
    interface_types: list[str]  # filter type interface yg dimonitor, e.g. ['ether', 'sfp']


@dataclass
class AppConfig:
    instance_name: str
    mikrotik: MikrotikConfig
    telegram: TelegramConfig
    monitor: MonitorConfig
    storage: StorageConfig
    logging: LoggingConfig
    customers: CustomersConfig
    health: HealthConfig


def load_config(path: str | Path) -> AppConfig:
    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    customers_raw = raw.get("customers", {"enabled": False, "source_url": "", "refresh_seconds": 21600})
    health_raw = raw.get(
        "health",
        {"enabled": True, "notify_interface": True, "notify_internet": True, "interface_types": ["ether", "sfp"]},
    )
    return AppConfig(
        instance_name=raw["instance_name"],
        mikrotik=MikrotikConfig(**raw["mikrotik"]),
        telegram=TelegramConfig(**raw["telegram"]),
        monitor=MonitorConfig(**raw["monitor"]),
        storage=StorageConfig(**raw["storage"]),
        logging=LoggingConfig(**raw.get("logging", {"level": "INFO", "file": None})),
        customers=CustomersConfig(**customers_raw),
        health=HealthConfig(**health_raw),
    )
